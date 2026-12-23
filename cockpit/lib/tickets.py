"""Ticket-provider abstraction — the single place that maps the `tickets` enum
(``none | linear | github | jira``) onto the per-provider functions.

Without this, the slow tick would sprinkle `provider == "github" ? github_x :
linear_x` ternaries across the prefetch / devdone path. `provider_for(cfg,
repo_entry)` resolves a repo to its `TicketProvider` (or None for
`tickets: none`); the rest of `cycle.py` then calls the provider's strategy
methods instead of branching on a name.

The provider holds the *pure* picks (the dev-done state/label name, the PR-body
footer parser) and the state-fetch (which differs by transport — Linear GraphQL
vs `gh issue view`) but normalizes to one shape: `{id: dev-done-comparable
state}`. The ctx-bound *write* path (the merge-done writer — markers, printing,
cached viewer) stays in `cycle.py` and dispatches on `provider.name`, since it's
orchestration, not a leaf strategy.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .config import (
    find_repos_by_ticket_key,
    github_dev_done,
    jira_api_token,
    jira_dev_done,
    jira_email,
    jira_merge_done,
    jira_site_url,
    jira_token_env,
    linear_api_key,
    linear_dev_done,
    linear_merge_done,
    linear_project,
    linear_team_keys,
    linear_token_env,
    load_config,
    repo_tickets,
    trello_api_key,
    trello_api_token,
    trello_boards,
    trello_dev_done,
    trello_key_env,
    trello_labels,
    trello_merge_done,
    trello_token_env,
)
from .gh import pr_body
from .github_issues import CONFIG_FIELDS as _GITHUB_CONFIG_FIELDS
from .github_issues import (
    GITHUB_ISSUE_SHORTHAND_RE,
    fetch_issues,
    issue_url,
    parse_github_issue_refs,
)
from .github_issues import fetch_my_open as _github_fetch_my_open
from .github_issues import viewer_login as _github_viewer_login
from .jira import CONFIG_FIELDS as _JIRA_CONFIG_FIELDS
from .jira import (
    JIRA_ISSUE_URL_RE,
    fetch_issue_statuses,
    fetch_issue_summaries,
    parse_jira_footer_links,
    parse_jira_footers,
)
from .jira import fetch_my_open as _jira_fetch_my_open
from .jira import fetch_myself as _jira_fetch_myself
from .jira import verify_project_keys as _jira_verify_keys
from .linear import CONFIG_FIELDS as _LINEAR_CONFIG_FIELDS
from .linear import (
    LINEAR_ISSUE_URL_RE,
    LINEAR_RE_CI,
    fetch_ticket_project,
    fetch_ticket_states,
    fetch_ticket_titles,
    parse_linear_footer_links,
    parse_linear_footers,
)
from .linear import fetch_my_open as _linear_fetch_my_open
from .linear import fetch_viewer_id as _linear_fetch_viewer_id
from .linear import verify_team_keys as _linear_verify_keys
from .slack import SLACK_URL_RE
from .trello import CONFIG_FIELDS as _TRELLO_CONFIG_FIELDS
from .trello import (
    TRELLO_CARD_URL_RE,
    card_short_link,
    fetch_card_board,
    fetch_card_handles,
    fetch_card_labels,
    fetch_card_lists,
    parse_trello_footer_links,
    parse_trello_footers,
)
from .trello import fetch_my_open as _trello_fetch_my_open
from .trello import fetch_myself as _trello_fetch_myself
from .trello import verify_boards as _trello_verify_boards

# ── config-field schema (drives preflight validation) ───────────────────────
#
# Each provider declares its own `CONFIG_FIELDS` (in `linear.py` / `github_issues
# .py`) as `(name, kind)` pairs; the common fields below apply to every provider.
# `kind` maps to a (predicate, human-description) here, so preflight validates a
# `tickets` block against the *active provider's* schema instead of a hardcoded
# field list — and rejects fields that don't belong to that provider.
_FIELD_KINDS: dict[str, tuple[Callable[[object], bool], str]] = {
    "str": (lambda v: isinstance(v, str), "a string"),
    "str_list": (
        lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v),
        "a list of strings",
    ),
    "bool": (lambda v: isinstance(v, bool), "true or false"),
    "str_or_str_list": (
        lambda v: isinstance(v, str)
        or (isinstance(v, list) and all(isinstance(x, str) for x in v)),
        "a string or a list of strings",
    ),
}

# Fields valid for every provider (in addition to `provider` itself).
# `inbox_states` is common because its meaning is provider-neutral (the state or
# list names the ticket inbox shows); GitHub accepts it here and warns at
# preflight instead (`_validate_inbox_states`) — issues are only open/closed.
# `mcp_server` is common for the same reason: "which MCP server reaches this
# repo's tracker" is one concept whatever the tracker is, so it stays a single
# field rather than a per-provider split (the `token_env` rule).
_COMMON_CONFIG_FIELDS: tuple[tuple[str, str], ...] = (
    ("close_on_merge", "bool"),
    ("inbox_states", "str_or_str_list"),
    ("mcp_server", "str"),
)

_PROVIDER_CONFIG_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "linear": _LINEAR_CONFIG_FIELDS,
    "github": _GITHUB_CONFIG_FIELDS,
    "jira": _JIRA_CONFIG_FIELDS,
    "trello": _TRELLO_CONFIG_FIELDS,
}


def tickets_field_errors(block: dict, provider_name: str) -> list[str]:
    """Validation errors for a `tickets` object `block` under `provider_name` —
    unknown fields and type mismatches — as ready-to-print messages (each begins
    `tickets.…`). Empty when valid. Pure: no exit, so preflight maps the first to
    its own `_die`. `none`/unknown providers accept only the common fields.

    The allowed set is composed from the *active* provider only, so a field name
    two providers share (`token_env`, declared by both Jira and Trello) validates
    under either without being accepted under Linear/GitHub.
    """
    allowed = dict(
        _COMMON_CONFIG_FIELDS + _PROVIDER_CONFIG_FIELDS.get(provider_name, ())
    )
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
    """A ticket provider's strategy. Pure/leaf — never touches the daemon's
    per-cycle state (that orchestration stays in `cycle.py`)."""

    name: str
    # (cfg, repo_entry) → the dev-done state/label name the `devdone=` pill
    # matches against (per-repo, since the `tickets` block can be repo-scoped).
    dev_done_value: Callable[[dict, dict | None], str]
    # (pr_body, repo_nwo) → the ids of the tickets the PR delivers.
    parse_footers: Callable[[str, str], list[str]]
    # (ids, repo_nwo, repo_dir, cfg, repo_entry) → {id: dev-done-comparable
    # state name}. The values compare casefold-equal to `dev_done_value(cfg,
    # repo_entry)` exactly when the ticket/issue is dev-done, so
    # `_track_dev_done` is provider-neutral.
    fetch_states: Callable[..., dict[str, str | None]]
    # (ids, repo_nwo, repo_dir, cfg, repo_entry) → {id: human-title or None}.
    # Same signature as `fetch_states`; the enrichment cockpit writes into the PR
    # cache so a statusline consumer (cship) shows the ticket name beside its id
    # without its own API round-trip. None per id on any failure/unset creds.
    # Trello returns the card *number* (`#122`) rather than a name — its id is an
    # opaque short link, so this is the only human handle it has (`ticket_display`).
    fetch_titles: Callable[..., dict[str, str | None]]
    # (ref, candidates, cfg) → the subset of `candidates` (config repo entries)
    # the ticket `ref` belongs to. The tiebreaker for a ticket id that routes to
    # more than one repo — the *identifier* carries only the outer container
    # (Linear team, Jira project key) or none at all (a Trello card short link),
    # and repos sharing one all match it. Called ONLY when a cheap match already
    # returned >1 candidate, so the providers that need a network fetch to answer
    # (Linear: the issue's project; Trello: the card's board) never pay for it in
    # the common single-match case. Returns `candidates` unchanged when it
    # can't improve on them — no repo configures the discriminator, the fetch
    # failed, or nothing matched — so an inconclusive narrow degrades to the
    # caller's existing ambiguity path rather than narrowing to zero.
    narrow_repos: Callable[[str, list[dict], dict], list[dict]]
    # (ref, *, repo_nwo, repo_dir, pr_number, body) → the ticket's web URL, or
    # None. GitHub builds it deterministically from ref + repo_nwo; Linear has no
    # constructable URL (workspace slug unknown), so it reads the PR body's
    # `Linear: [ID](url)` footer link via repo_dir + pr_number. Both ignore the
    # kwargs the other needs — the TUI's "open ticket" action passes every one of
    # them so neither provider has to branch on the caller.
    #
    # `body` is the PR body when the caller already holds it, and it makes the
    # three footer-reading providers network-free: the daemon has `pr.body` every
    # cycle, so it resolves the URL for the PR cache without a `gh pr body` of its
    # own. Passing it skips the fetch entirely; omitting it keeps the fetch, so a
    # caller that holds no body is unaffected.
    ticket_url: Callable[..., str | None]
    # (cfg, repo_entry) → the strings that scope this repo's slice of the
    # tracker: the Linear team keys / Jira project keys a repo declares in
    # `tickets.keys`, or the Trello board in `tickets.board`. GitHub returns
    # nothing — a GitHub issue's identifier carries its own repo, so its scope is
    # the repo list itself.
    #
    # The ticket inbox unions these across the repos sharing one credential and
    # hands the union to `fetch_my_open`, which is what lets the collector stay
    # provider-neutral: without it, the caller would have to know that "the
    # scoping field" is `keys` for two providers, `board` for a third and absent
    # for the fourth — a provider-name branch in exactly the place this class
    # exists to remove one from.
    inbox_scopes: Callable[[dict, dict | None], list[str]]
    # (cfg, repo_entry) → the state names that mean "this is no longer work to
    # start": `dev_done` and `merge_done`, the two the `devdone=` pill and the
    # merge writer already key off. The ticket inbox drops a ticket sitting in
    # one of them, casefold-matched against the `state` `fetch_my_open` returns.
    #
    # A tracker's own "active" filter can't answer this: a workspace that names
    # its review and shipped columns as started/unstarted types (or, on Trello,
    # has no state vocabulary at all beyond the list a card sits in) reports a
    # merged ticket as assigned and open forever. Empty for GitHub, whose
    # `dev_done` is a *label* rather than a state — its fetch is already
    # `--state=open`, so there is nothing here to compare against.
    done_values: Callable[[dict, dict | None], list[str]]
    # (scopes, nwos, cfg, repo_entry) → every ticket assigned to me that is in an
    # active state, newest first, as `{"id", "team", "title", "state", "url",
    # "updated_at"}` dicts of plain strings. The ticket inbox's fetch.
    #
    # ONE round-trip per call, and the call is per *credential group* rather than
    # per repo — a team key is scoped to the workspace the credential opens, so
    # asking one org's workspace about another's ticket answers about a different
    # issue that merely shares an identifier (the same trap `_secret_fingerprint`
    # and `_linear_narrow_repos`' grouping exist for). `scopes` is the union from
    # `inbox_scopes` and `nwos` the group's `owner/repo` list; each provider reads
    # the one it needs and ignores the other, like `ticket_url`'s kwargs. `states`
    # is the group's union of `tickets.inbox_states` (None when unset); set, it
    # replaces the provider's built-in active filter outright — the done drop is
    # the caller's to skip.
    #
    # `None` means the tracker could NOT be asked; `[]` means it answered with
    # nothing. Collapsing the two would make a network blip read as "you have
    # nothing assigned" and blank a bucket, which is the failure
    # `ReviewFolds.partial` was written for — so the distinction is carried all
    # the way from each leaf's transport up to `TicketInbox.partial`.
    fetch_my_open: Callable[..., list[dict[str, str]] | None]
    # (cfg, repo_entry) → the env var *names* this provider needs credentials in,
    # resolved for that repo (so a per-org `token_env` yields the org's name).
    # Names only — a value never reaches this seam. Empty for GitHub, which
    # authenticates through `gh`; two for Trello, which needs a key *and* a token.
    # `preflight` warns on the unset ones so a missing credential surfaces at
    # start rather than as a silently unresolved ticket cell cycles later.
    credential_envs: Callable[[dict, dict | None], list[str]]
    # (cfg, repo_entry, repo_dir) → the identity the repo's resolved credential
    # authenticates as ("me"), or None when the tracker could NOT be asked. The
    # connection half of `lib/ticket_check.py`, and the one thing every other
    # ticket read already depends on: each provider's own only-mine gate already
    # fetches this (`linear.fetch_viewer_id`, the two `fetch_myself`s,
    # `github_issues.viewer_login`), so this is an adapter rather than a new
    # round-trip shape. `repo_dir` is GitHub's — `gh` derives the API host from
    # the cwd's origin remote — and ignored by the other three, like
    # `ticket_url`'s kwargs.
    whoami: Callable[..., str | None]
    # (scopes, cfg, repo_entry) → the subset of `scopes` the tracker confirms it
    # knows: the Linear teams / Jira projects / Trello boards that actually
    # exist under this credential. None when it couldn't be asked; `[]` when it
    # recognised none. An empty `scopes` short-circuits to `[]` with no call.
    #
    # The scope check is what a connection check alone can't give: a typo'd
    # `tickets.keys` or `tickets.board` authenticates fine and then answers with
    # nothing, which is byte-identical to having no tickets assigned. GitHub
    # declares no scopes (`inbox_scopes` is empty — an issue ref carries its own
    # repo), so it has nothing to verify and never calls out.
    verify_scopes: Callable[..., list[str] | None]


def _github_fetch_states(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{ref: state}` for GitHub issues. The value is the configured dev-done
    label (`github_dev_done`) when the issue carries it, else the issue's
    open/closed state — so the same casefold comparison in `_track_dev_done`
    lights the pill for a dev-done issue exactly as it does for a Linear ticket
    in its dev-done state. Unreadable issues map to None.
    """
    label = github_dev_done(cfg, repo_entry)
    label_cf = label.casefold()
    issues = fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir)
    out: dict[str, str | None] = {}
    for ref, issue in issues.items():
        if issue and label_cf in (issue.get("labels") or []):
            out[ref] = label
        else:
            out[ref] = (issue or {}).get("state")
    return out


def _github_fetch_titles(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{ref: issue-title or None}`. `fetch_issues` already returns the title, so
    this just projects it. Unreadable issues map to None."""
    issues = fetch_issues(ids, repo_nwo=repo_nwo, repo_dir=repo_dir)
    return {ref: (issue or {}).get("title") for ref, issue in issues.items()}


def _github_ticket_url(
    ref: str,
    *,
    repo_nwo: str | None = None,
    repo_dir: str | None = None,
    pr_number: int | None = None,
    body: str | None = None,
) -> str | None:
    """Deterministic GitHub issue URL from the delivered ref + the PR's repo nwo.
    No network: `repo_dir`/`pr_number`/`body` are unused (kept for the uniform
    `ticket_url` signature)."""
    return issue_url(ref, repo_nwo)


def _footer_url(
    parse: Callable[[str], list[tuple[str, str]]],
    ref: str,
    *,
    repo_dir: str | None,
    pr_number: int | None,
    body: str | None,
) -> str | None:
    """The delivery-footer link for `ref`, shared by the three providers whose
    ticket URL can only be *read* rather than constructed (Linear's workspace
    slug, Jira's site, Trello's board/card slug are all unknown from the id).

    `body` short-circuits the fetch when the caller already holds the PR body —
    the daemon does, every cycle, so it resolves these URLs for the PR cache
    without a `gh pr body` per ticket. Without one, `repo_dir` + `pr_number`
    fetch it, which is the TUI's fallback path for a not-yet-restamped cache."""
    if body is None:
        if not repo_dir or not pr_number:
            return None
        body = pr_body(Path(repo_dir), pr_number)
    url = dict(parse(body)).get(ref)
    # A PR body is author-controlled; only a web URL may reach `open_url`.
    if not url:
        return None
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:  # e.g. `http://[x` — a malformed IPv6 netloc
        return None
    return url if scheme in ("http", "https") else None


def _linear_ticket_url(
    ref: str,
    *,
    repo_nwo: str | None = None,
    repo_dir: str | None = None,
    pr_number: int | None = None,
    body: str | None = None,
) -> str | None:
    """The Linear ticket URL — read from the PR body's `Linear: [ID](url)` footer
    link (the canonical URL can't be hand-constructed; the workspace slug isn't
    known). Takes the body directly, or fetches it from `repo_dir` (the worktree,
    so `gh` resolves the repo) + `pr_number`; `repo_nwo` is unused. None when the
    body can't be fetched or has no matching footer link."""
    return _footer_url(
        parse_linear_footer_links,
        ref.upper(),
        repo_dir=repo_dir,
        pr_number=pr_number,
        body=body,
    )


def _linear_fetch_states(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{id: workflow-state name}` via the batched Linear query (one per team).
    The API key is resolved per-repo (`config.linear_api_key` → the env var named
    by `tickets.token_env`), so two orgs can use different Linear workspaces.
    repo_nwo/repo_dir are unused, kept for a uniform `fetch_states` signature.
    """
    return fetch_ticket_states(ids, api_key=linear_api_key(cfg, repo_entry))


def _linear_fetch_titles(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{id: title}` via the batched Linear query (one per team). Same per-repo
    key resolution as `_linear_fetch_states`; repo_nwo/repo_dir unused, kept for
    the uniform `fetch_titles` signature."""
    return fetch_ticket_titles(ids, api_key=linear_api_key(cfg, repo_entry))


def _jira_fetch_states(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{key: status name}` via the Jira REST API (one GET per key). `site_url`
    and `email` come from the `tickets` config block; the token from the env var
    named by `tickets.token_env` (default `JIRA_API_TOKEN`), resolved per-repo so
    two orgs can hit different Jira sites. The repo_nwo/repo_dir kwargs are
    unused, kept for a uniform `fetch_states` signature. All keys map to None
    when the site or email is unconfigured (feature off)."""
    site = jira_site_url(cfg, repo_entry)
    email = jira_email(cfg, repo_entry)
    if not site or not email:
        return {i: None for i in ids}
    return fetch_issue_statuses(
        ids, site_url=site, email=email, token=jira_api_token(cfg, repo_entry)
    )


def _jira_fetch_titles(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{key: summary}` via the Jira REST API (one GET per key). All keys map to
    None when the site or email is unconfigured (feature off)."""
    site = jira_site_url(cfg, repo_entry)
    email = jira_email(cfg, repo_entry)
    if not site or not email:
        return {i: None for i in ids}
    return fetch_issue_summaries(
        ids, site_url=site, email=email, token=jira_api_token(cfg, repo_entry)
    )


def _jira_ticket_url(
    ref: str,
    *,
    repo_nwo: str | None = None,
    repo_dir: str | None = None,
    pr_number: int | None = None,
    body: str | None = None,
) -> str | None:
    """The Jira issue URL — read from the PR body's `Jira: [PROJ-123](url)` footer
    link, uniform with Linear's `_linear_ticket_url` (the cfg-less `ticket_url`
    signature can't thread `site_url`, and the delivery footer carries the URL
    anyway). Takes the body directly, or fetches it from `repo_dir` + `pr_number`;
    None when the body can't be fetched or has no matching footer link."""
    return _footer_url(
        parse_jira_footer_links,
        ref.upper(),
        repo_dir=repo_dir,
        pr_number=pr_number,
        body=body,
    )


def _trello_fetch_states(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{short_link: list-name}` via the Trello REST API (one GET per card). The
    key+token are resolved per-repo (the env vars named by `tickets.key_env` /
    `tickets.token_env`, defaults `TRELLO_API_KEY`/`TRELLO_API_TOKEN`), so two
    orgs can use different Trello accounts. repo_nwo/repo_dir are unused, kept
    for a uniform `fetch_states` signature. All ids map to None when creds are
    unset (feature off)."""
    return fetch_card_lists(
        ids,
        key=trello_api_key(cfg, repo_entry),
        token=trello_api_token(cfg, repo_entry),
    )


def _trello_fetch_titles(
    ids: list[str],
    *,
    repo_nwo: str,
    repo_dir: str,
    cfg: dict,
    repo_entry: dict | None = None,
) -> dict[str, str | None]:
    """`{short_link: card_number}` (`#122`, card-name fallback) via the Trello
    REST API (one GET per card) — the handle a renderer shows instead of the
    opaque short link. Same per-repo cred resolution as `_trello_fetch_states`.
    All ids map to None when creds are unset (feature off)."""
    return fetch_card_handles(
        ids,
        key=trello_api_key(cfg, repo_entry),
        token=trello_api_token(cfg, repo_entry),
    )


def _trello_ticket_url(
    ref: str,
    *,
    repo_nwo: str | None = None,
    repo_dir: str | None = None,
    pr_number: int | None = None,
    body: str | None = None,
) -> str | None:
    """The Trello card URL — read from the PR body's `Trello: [title](url)` footer
    link (uniform with Linear/Jira; a card URL can't be hand-constructed from the
    short link without the board/card slug). Takes the body directly, or fetches
    it from `repo_dir` + `pr_number`; None when the body can't be fetched or has
    no matching footer link. The short link is case-sensitive, so the lookup keys
    on `ref` verbatim (no upper/lower)."""
    return _footer_url(
        parse_trello_footer_links,
        ref,
        repo_dir=repo_dir,
        pr_number=pr_number,
        body=body,
    )


def _keys_scope(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    """`inbox_scopes` for the two providers whose scope is the identifier prefix
    a repo declares in `tickets.keys` — a Linear team, a Jira project."""
    return [str(k) for k in linear_team_keys(cfg, repo_entry) if k]


def _no_scope(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    """`inbox_scopes` for GitHub, whose issue identifiers carry their own repo —
    the `nwos` list already scopes the fetch, so there is nothing to union."""
    return []


def _done_values(
    dev: Callable[[dict, dict | None], str],
    merge: Callable[[dict, dict | None], str],
) -> Callable[[dict, dict | None], list[str]]:
    """`done_values` for the three providers whose ticket carries a named state:
    its configured `dev_done` and `merge_done`, minus the unset ones."""

    def resolve(cfg: dict, repo_entry: dict | None = None) -> list[str]:
        return [v for v in (dev(cfg, repo_entry), merge(cfg, repo_entry)) if v]

    return resolve


def _no_done(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    """`done_values` for GitHub: an issue is open or closed, and `fetch_my_open`
    already asks only for the open ones."""
    return []


def _trello_scope(cfg: dict, repo_entry: dict | None = None) -> list[str]:
    """`inbox_scopes` for Trello: the boards this repo's work lives on, from
    `tickets.board` (a name or a list of them)."""
    return trello_boards(cfg, repo_entry)


def _linear_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """Assigned-to-me Linear tickets in an active state — or, with `states`, in
    exactly those states (`tickets.inbox_states`, case-exact). `nwos` unused —
    Linear scopes by team key, not by repo."""
    return _linear_fetch_my_open(
        scopes, api_key=linear_api_key(cfg, repo_entry), states=states
    )


def _jira_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """Assigned-to-me Jira issues that aren't Done — or, with `states`, in
    exactly those statuses (`tickets.inbox_states`, casefolded). Empty when the
    site or email is unconfigured (feature off); `nwos` unused."""
    site = jira_site_url(cfg, repo_entry)
    email = jira_email(cfg, repo_entry)
    if not site or not email:
        return []
    return _jira_fetch_my_open(
        scopes,
        site_url=site,
        email=email,
        token=jira_api_token(cfg, repo_entry),
        states=states,
    )


def _github_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """Assigned-to-me open GitHub issues across the group's repos. `scopes` is
    unused — GitHub's scope is `nwos`, which is why `inbox_scopes` is empty.
    `states` is unused too (issues are only open/closed) — accepted so the
    uniform call site holds; `preflight._validate_inbox_states` warns when a
    GitHub repo sets it."""
    return _github_fetch_my_open(nwos or [])


def _trello_my_open(
    scopes: list[str],
    *,
    nwos: list[str] | None = None,
    cfg: dict,
    repo_entry: dict | None = None,
    states: list[str] | None = None,
) -> list[dict[str, str]] | None:
    """Open Trello cards I'm a member of, restricted to the group's boards.
    `nwos` unused.

    **A group declaring no board contributes nothing**, and this is the one
    provider where an empty scope is not "ask about everything". A Linear API key
    opens exactly one workspace and a `gh` search is bounded by `nwos`, so an
    unscoped fetch there still only reaches an org cockpit is configured for. A
    Trello *account* spans every board the user was ever added to — clients, side
    projects, someone else's planning board — none of which any repo in the
    config names. Unscoped, the inbox filled with a personal Trello account
    instead of the work cockpit tracks.

    `[]` rather than None: with no board declared the feature is deterministically
    off, not transiently unreachable — the same shape unset credentials take.

    `states` (`tickets.inbox_states`) filters the cards to the listed *list*
    names, casefolded, client-side — a card's only state is the list it sits in,
    and Trello's REST list call can't filter by name."""
    if not scopes:
        return []
    cards = _trello_fetch_my_open(
        scopes,
        key=trello_api_key(cfg, repo_entry),
        token=trello_api_token(cfg, repo_entry),
    )
    if cards is None or not states:
        return cards
    wanted = {s.casefold() for s in states}
    return [c for c in cards if str(c.get("state") or "").casefold() in wanted]


def _linear_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    """`whoami` for Linear: the API key's own user id. `repo_dir` unused."""
    return _linear_fetch_viewer_id(api_key=linear_api_key(cfg, repo_entry))


def _jira_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    """`whoami` for Jira: the authenticated account id. `repo_dir` unused."""
    site = jira_site_url(cfg, repo_entry)
    email = jira_email(cfg, repo_entry)
    if not site or not email:
        return None
    return _jira_fetch_myself(
        site_url=site, email=email, token=jira_api_token(cfg, repo_entry)
    )


def _trello_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    """`whoami` for Trello: the authenticated member id. `repo_dir` unused."""
    return _trello_fetch_myself(
        key=trello_api_key(cfg, repo_entry),
        token=trello_api_token(cfg, repo_entry),
    )


def _github_whoami(
    cfg: dict, repo_entry: dict | None = None, repo_dir: str | None = None
) -> str | None:
    """`whoami` for GitHub: the `gh` login. `repo_dir` is the one provider that
    needs it — `gh` derives the API host from the cwd's origin remote, so an
    enterprise tenant answers only when the call is made inside the repo."""
    return _github_viewer_login(repo_dir=repo_dir)


def _linear_verify_scopes(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    """`verify_scopes` for Linear: which declared `tickets.keys` name a team in
    the workspace this credential opens."""
    return _linear_verify_keys(scopes, api_key=linear_api_key(cfg, repo_entry))


def _jira_verify_scopes(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    """`verify_scopes` for Jira: which declared `tickets.keys` name a project on
    this site."""
    site = jira_site_url(cfg, repo_entry)
    email = jira_email(cfg, repo_entry)
    if not site or not email:
        return None
    return _jira_verify_keys(
        scopes,
        site_url=site,
        email=email,
        token=jira_api_token(cfg, repo_entry),
    )


def _trello_verify_scopes(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    """`verify_scopes` for Trello: which declared `tickets.board` names an open
    board on this account."""
    return _trello_verify_boards(
        scopes,
        key=trello_api_key(cfg, repo_entry),
        token=trello_api_token(cfg, repo_entry),
    )


def _no_verify_scopes(
    scopes: list[str], *, cfg: dict, repo_entry: dict | None = None
) -> list[str] | None:
    """`verify_scopes` for GitHub, which declares no scope to verify — an issue
    ref carries its own `owner/repo`. Reaches nothing."""
    return []


def _no_narrow(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """`narrow_repos` for a provider whose identifier already resolves the repo as
    far as it can: GitHub (the issue ref carries `owner/repo`, so routing never
    reaches an ambiguous set) and Jira (its "project" **is** the key prefix the
    free match already used — the Linear *team* analogue, not the Linear *project*
    one — so there is no container left below it to discriminate on). Leaves the
    candidates alone."""
    return candidates


def _linear_narrow_repos(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Narrow `candidates` to the repos whose `tickets.project` is the Linear
    project ticket `ref` belongs to.

    The many-repos-one-team case: they all declare the same `tickets.keys`, so the
    identifier alone matches every one of them. The project isn't in the
    identifier, so this costs one GraphQL fetch — paid only here, i.e. only once
    the free key match came back ambiguous.

    Returns `candidates` untouched when no candidate declares a project, the fetch
    fails, or the resolved project matches none of them — so the caller's existing
    "ambiguous, fall back" path still runs instead of this narrowing to zero.

    Candidates are grouped by their **resolved credential** (`linear_token_env`,
    which walks repo → org → global → default), and each group is asked with its
    own key. A team key is *workspace*-scoped, so two orgs on separate Linear
    workspaces can each own an `ENG` team and both match `ENG-1234` — querying one
    org's workspace about the other's ticket would answer about a *different*
    issue that merely shares an identifier, and mis-route the spawn. Grouping is
    also why this costs exactly one fetch in the ordinary single-workspace case:
    the extra round-trips appear only when the candidates genuinely span
    workspaces, which is the only way to answer correctly. Repos declaring no
    project never join a group, so they never trigger a fetch.

    Groups are tried in config order and the first confident hit wins. Two
    workspaces both holding a live `ENG-1234` in a project some repo claims is
    irreducibly ambiguous — the identifier cannot distinguish them — so first-hit
    is as good as any rule and never worse than the un-narrowed fallback.
    """
    by_env: dict[str, list[dict]] = {}
    for repo in candidates:
        if linear_project(cfg, repo):
            by_env.setdefault(linear_token_env(cfg, repo), []).append(repo)
    for group in by_env.values():
        key = linear_api_key(cfg, group[0])
        if not key:
            continue
        project = fetch_ticket_project(ref, api_key=key)
        if not project:
            continue
        wanted = project.casefold()
        hit = [r for r in group if (linear_project(cfg, r) or "").casefold() == wanted]
        if hit:
            return hit
    return candidates


def _trello_narrow_repos(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Narrow `candidates` to the repos whose `tickets.board` is the board the
    card `ref` (a card URL or a bare short link) lives on.

    Trello's whole route, not a tiebreaker: a short link carries no board, no
    project and no key prefix, so there is nothing free to match on first — which
    is exactly why the *caller* only reaches this once some repo has opted in by
    declaring a `board`. A candidate declaring none never joins a group, so a
    config with no boards costs zero network calls and narrows nothing.

    Mirrors `_linear_narrow_repos`'s three properties. It never narrows to zero
    (no board configured, the fetch failed, or the resolved board matches nobody →
    `candidates` unchanged, so the caller's ambiguity path still runs). It groups
    candidates by their **resolved credential pair** (`trello_key_env` +
    `trello_token_env`, each walking repo → org → global → default) and asks each
    group with its own key+token: a board name is *account*-scoped exactly as a
    Linear team key is workspace-scoped, so two orgs can each own an "Engineering"
    board, and asking one account about the other's card answers about a different
    card — or 404s — and mis-routes the spawn. And it is routing-only: nothing
    downstream reads `board`. Groups are tried in config order, first confident hit
    wins, and a group whose credentials are unset is skipped (it can't be asked).
    """
    short = card_short_link(ref) or ref
    by_creds: dict[tuple[str, str], list[dict]] = {}
    for repo in candidates:
        if trello_boards(cfg, repo):
            creds = (trello_key_env(cfg, repo), trello_token_env(cfg, repo))
            by_creds.setdefault(creds, []).append(repo)
    for group in by_creds.values():
        key = trello_api_key(cfg, group[0])
        token = trello_api_token(cfg, group[0])
        if not key or not token:
            continue
        board = fetch_card_board(short, key=key, token=token)
        if not board:
            continue
        wanted = board.casefold()
        hit = [
            r for r in group if wanted in {b.casefold() for b in trello_boards(cfg, r)}
        ]
        if hit:
            return _narrow_by_label(short, hit, cfg, key=key, token=token)
    return candidates


def _narrow_by_label(
    short: str, hit: list[dict], cfg: dict, *, key: str, token: str
) -> list[dict]:
    """Narrow board-matched repos by `tickets.label` — stage three, for the
    several-repos-one-board shape the board alone cannot resolve.

    Runs only on a still-ambiguous set where some repo claims a label, so the
    ordinary one-repo-per-board config never pays its round-trip. Like every other
    narrowing pass it **never narrows to zero**: an inconclusive fetch, or a card
    whose labels match nobody while every candidate claims one, returns `hit`
    untouched so the caller's ambiguity path still runs.

    A repo declaring **no** label is the board's default and takes every card no
    label claims — which is what keeps the common case automatic: one repo marks
    its work (`label: "infra"`), its sibling declares nothing, and an unlabelled
    card routes to the sibling rather than refusing. A claimed label wins over
    that default, or the two would tie on every marked card.
    """
    if len(hit) < 2 or not any(trello_labels(cfg, r) for r in hit):
        return hit
    labels = fetch_card_labels(short, key=key, token=token)
    if labels is None:
        return hit
    carried = {lb.casefold() for lb in labels}
    claimed = [
        r for r in hit if carried & {lb.casefold() for lb in trello_labels(cfg, r)}
    ]
    if claimed:
        return claimed
    return [r for r in hit if not trello_labels(cfg, r)] or hit


LINEAR = TicketProvider(
    name="linear",
    dev_done_value=linear_dev_done,
    parse_footers=lambda body, _nwo: parse_linear_footers(body),
    fetch_states=_linear_fetch_states,
    fetch_titles=_linear_fetch_titles,
    narrow_repos=_linear_narrow_repos,
    inbox_scopes=_keys_scope,
    done_values=_done_values(linear_dev_done, linear_merge_done),
    fetch_my_open=_linear_my_open,
    ticket_url=_linear_ticket_url,
    credential_envs=lambda cfg, repo: [linear_token_env(cfg, repo)],
    whoami=_linear_whoami,
    verify_scopes=_linear_verify_scopes,
)

JIRA = TicketProvider(
    name="jira",
    dev_done_value=jira_dev_done,
    parse_footers=lambda body, _nwo: parse_jira_footers(body),
    fetch_states=_jira_fetch_states,
    fetch_titles=_jira_fetch_titles,
    narrow_repos=_no_narrow,
    inbox_scopes=_keys_scope,
    done_values=_done_values(jira_dev_done, jira_merge_done),
    fetch_my_open=_jira_my_open,
    ticket_url=_jira_ticket_url,
    credential_envs=lambda cfg, repo: [jira_token_env(cfg, repo)],
    whoami=_jira_whoami,
    verify_scopes=_jira_verify_scopes,
)

GITHUB = TicketProvider(
    name="github",
    dev_done_value=github_dev_done,
    parse_footers=parse_github_issue_refs,
    fetch_states=_github_fetch_states,
    fetch_titles=_github_fetch_titles,
    narrow_repos=_no_narrow,
    inbox_scopes=_no_scope,
    done_values=_no_done,
    fetch_my_open=_github_my_open,
    ticket_url=_github_ticket_url,
    # `gh` owns the auth; there is no cockpit-read env var to warn about.
    credential_envs=lambda _cfg, _repo: [],
    whoami=_github_whoami,
    verify_scopes=_no_verify_scopes,
)

TRELLO = TicketProvider(
    name="trello",
    dev_done_value=trello_dev_done,
    parse_footers=lambda body, _nwo: parse_trello_footers(body),
    fetch_states=_trello_fetch_states,
    fetch_titles=_trello_fetch_titles,
    narrow_repos=_trello_narrow_repos,
    inbox_scopes=_trello_scope,
    done_values=_done_values(trello_dev_done, trello_merge_done),
    fetch_my_open=_trello_my_open,
    ticket_url=_trello_ticket_url,
    credential_envs=lambda cfg, repo: [
        trello_key_env(cfg, repo),
        trello_token_env(cfg, repo),
    ],
    whoami=_trello_whoami,
    verify_scopes=_trello_verify_scopes,
)

_PROVIDERS: dict[str, TicketProvider] = {
    "linear": LINEAR,
    "github": GITHUB,
    "jira": JIRA,
    "trello": TRELLO,
}


def provider_for(
    cfg: dict | None = None, repo_entry: dict | None = None
) -> TicketProvider | None:
    """The repo's `TicketProvider`, or None for `tickets: none` — the single
    entry point the slow tick uses instead of branching on the enum string."""
    return _PROVIDERS.get(repo_tickets(cfg, repo_entry))


def _narrow_candidates(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Stage two of the two-stage route: the paid tiebreak, applied only to a
    still-ambiguous set.

    Split out from `_route_by_ticket` so a caller can have the surviving *set*
    rather than only the verdict — the ticket inbox offers those survivors as a
    picker, and re-deriving them would let the offer disagree with the route.
    A single match still never pays a fetch, and `narrow_repos` never narrows to
    zero.
    """
    if len(candidates) > 1:
        provider = provider_for(cfg, candidates[0])
        if provider is not None:
            return provider.narrow_repos(ref, candidates, cfg)
    return candidates


def ticket_repo_candidates(mode: str, value: str, cfg: dict) -> list[dict]:
    """The repos a ticket in `mode` could route to — stage one of the two-stage
    route, free and offline, per provider.

    One function because three callers must ask the identical question: `cockpit
    new`, which may fall back to cwd discovery when the set can't be reduced;
    the TUI's ticket inbox, which may not — it names no repo, so its cwd is the
    *daemon's* and a fallback lands the worktree in whatever repo the daemon
    happens to be standing in; and that inbox's routing markers, which paint the
    same verdict a row ahead of the keypress. `route_ticket_repos` is the
    inbox's entry point, `app._ticket_routes` the markers'.
    """
    if mode == "trello":
        # A card short link carries no board, project or key prefix, so there is
        # no free match to gate the fetch on — declaring `tickets.board` IS the
        # opt-in, and with none declared the set is empty and no network is used.
        return [r for r in cfg.get("repos", []) if trello_boards(cfg, r)]
    if mode == "linear":
        # `tickets.keys` serves Linear *and* Jira. Gated on a provider being
        # configured on the **candidates**, not globally: a provider declared per
        # repo or on a shared `orgs` block is invisible to a bare
        # `provider_for(cfg)`, which switched routing off for exactly the configs
        # that most need it.
        cands = find_repos_by_ticket_key(value)
        if any(provider_for(cfg, r) is not None for r in cands):
            return cands
    return []


def route_ticket_repos(source: str) -> list[str]:
    """Every repo name ticket `source` could route to, after both stages.

    The whole of `cockpit new`'s ticket routing, minus the cwd fallback, exposed
    for the one caller that has no meaningful cwd to fall back to. May pay one
    provider `narrow_repos` round-trip, so call it off the UI thread.

    The *set*, not the verdict, because the two ends of an ambiguity read
    differently: one name routes, none means nothing claims the ticket and the
    caller must refuse, and several is the case the ticket inbox answers with a
    picker. Collapsing those last two to None (as this returned before) left the
    picker re-deriving candidates the route had already narrowed, which is how
    an offer and a route come to disagree.
    """
    cfg = load_config()
    mode, value, _nwo_hint = detect_source(source)
    cands = _narrow_candidates(value, ticket_repo_candidates(mode, value, cfg), cfg)
    return [str(c["name"]) for c in cands if c.get("name")]


# Any host: the `/pull/N`, `/issues/N` and `/actions/runs/N` path is the GitHub
# signature, so GHE URLs classify like github.com ones. Non-capturing.
_GITHUB_URL_PREFIX = r"https?://[^/\s]+"
# Spawn-only: `github_issues.GITHUB_ISSUE_URL_RE` stays github.com-only, since
# its `issue_url` builds github.com links.
_ISSUE_URL_RE = re.compile(
    rf"{_GITHUB_URL_PREFIX}/([\w.-]+/[\w.-]+)/issues/(\d+)", re.IGNORECASE
)


def detect_source(value: str) -> tuple[str, str, str | None]:
    """Classify positional into (mode, resolved_value, nwo_hint).

    `nwo_hint` is `<owner>/<repo>` when a full GitHub URL was parsed, on
    github.com or a GHE host (`git.url_host` gives the host), else None. The
    caller uses it to route the spawn to the right configured repo when invoked
    from outside its tree.

    Modes:
      - `pr`      : GitHub PR URL or `#N`. Bare integers stay `branch`.
      - `gh-issue`: GitHub issue URL, or the `i#N` / `gh#N` shorthand. `value`
                    is the issue number; `nwo_hint` is `<owner>/<repo>` for the
                    URL form (the shorthand carries no repo, routed via --repo/cwd).
                    A bare `#N` stays `pr` (PRs and issues share a number space).
      - `actions` : GitHub Actions run URL (optionally job-scoped).
                    `value` is `<run_id>` or `<run_id>:<job_id>`.
      - `slack`   : Slack message/thread permalink. `value` is the URL verbatim
                    (the spawned Claude reads the thread via the Slack MCP).
      - `trello`  : Trello card URL (`trello.com/c/<shortLink>`). `value` is the
                    URL verbatim (the spawned Claude reads the card via the
                    Trello MCP; the branch is a codename, like `slack`).
      - `linear`  : whole positional matches `[A-Z]{2,6}-\\d+` (case-insensitive),
                    or a Linear / Jira issue URL — the key is pulled out of the
                    path, so a URL needs no shape guard and covers keys the bare
                    form can't (`R2D2-7`). Normalised to uppercase in `value`.
                    Jira shares this mode: the keys have the same shape and the
                    active provider picks the prompt (see the `mode == "linear"`
                    branch in `main`).
      - `branch`  : anything else; local/remote/new resolved by create_worktree.
    """
    m = re.match(rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/pull/(\d+)", value)
    if m:
        return "pr", m.group(2), m.group(1)
    m = _ISSUE_URL_RE.fullmatch(value)
    if m:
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
    if TRELLO_CARD_URL_RE.match(value):
        return "trello", value, None
    m = LINEAR_ISSUE_URL_RE.match(value) or JIRA_ISSUE_URL_RE.match(value)
    if m:
        return "linear", m.group(1).upper(), None
    m = GITHUB_ISSUE_SHORTHAND_RE.fullmatch(value)
    if m:
        return "gh-issue", m.group(1), None
    if re.fullmatch(r"#\d+", value):
        return "pr", value.lstrip("#"), None
    if LINEAR_RE_CI.fullmatch(value):
        return "linear", value.upper(), None
    return "branch", value, None
