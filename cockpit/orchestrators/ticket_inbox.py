from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from cockpit.lib.cache import prune_ticket_inboxes, write_ticket_inbox
from cockpit.lib.config import ticket_inbox_states
from cockpit.lib.linear import extract_ticket
from cockpit.lib.ticket_check import all_buckets
from cockpit.lib.tickets import TicketProvider, provider_for


def active_ids(branches: Iterable[str], delivered: Iterable[str]) -> set[str]:
    ids = {found.casefold() for b in branches if (found := extract_ticket(b))}
    ids |= {str(d).casefold() for d in delivered if d}
    return ids


@dataclass(frozen=True)
class InboxRepo:
    bucket: str
    provider_name: str
    cred: tuple[
        str, ...
    ]  # credential env-var names (never values): the fetch grouping key
    scopes: tuple[str, ...]
    nwo: str
    repo_entry: dict = field(compare=False, hash=False)


@dataclass
class TicketInbox:
    repos: list[InboxRepo] = field(default_factory=list)
    active: set[str] = field(default_factory=set)
    # cycle missed a repo: buckets would shrink, so every write is suspended
    partial: bool = False

    def add(
        self,
        *,
        bucket: str,
        provider_name: str,
        cred: tuple[str, ...],
        scopes: tuple[str, ...],
        nwo: str,
        repo_entry: dict,
    ) -> None:
        if bucket:
            self.repos.append(
                InboxRepo(bucket, provider_name, cred, scopes, nwo, repo_entry)
            )


def _drop_done(
    tickets: list[dict], provider: TicketProvider, cfg: dict, repo_entry: dict
) -> list[dict]:
    done = {v.casefold() for v in provider.done_values(cfg, repo_entry) if v}
    if not done:
        return tickets
    return [t for t in tickets if str(t.get("state") or "").casefold() not in done]


def _dedup(tickets: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for ticket in tickets:
        key = str(ticket.get("id") or "").casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(ticket)
    out.sort(key=lambda t: str(t.get("updated_at") or ""), reverse=True)
    return out


def publish(
    inbox: TicketInbox, cfg: dict, *, dry: bool = False
) -> dict[str, list[dict]]:
    groups: dict[tuple, list[InboxRepo]] = {}
    for repo in inbox.repos:
        groups.setdefault((repo.provider_name, repo.cred, repo.bucket), []).append(repo)
    fetched: dict[str, list[dict]] = {}
    failed: set[str] = set()
    for (_p, _c, bucket), group in groups.items():
        rep = group[0].repo_entry
        provider = provider_for(cfg, rep)
        if provider is None:
            continue
        scopes = sorted({s for r in group for s in r.scopes})
        nwos = sorted({r.nwo for r in group if r.nwo})
        states = sorted(
            {s for r in group for s in ticket_inbox_states(cfg, r.repo_entry)}
        )
        tickets = provider.fetch_my_open(
            scopes, nwos=nwos, cfg=cfg, repo_entry=rep, states=states or None
        )
        if tickets is None:
            failed.add(bucket)
            continue
        if not states:
            tickets = _drop_done(tickets, provider, cfg, rep)
        fetched.setdefault(bucket, []).extend(tickets)
    if inbox.partial:
        return {}
    if not dry:
        prune_ticket_inboxes(set(all_buckets(cfg)))
    written: dict[str, list[dict]] = {}
    for bucket, tickets in fetched.items():
        if bucket in failed:
            continue
        deduped = _dedup(tickets)
        for ticket in deduped:
            ticket["in_flight"] = str(ticket.get("id") or "").casefold() in inbox.active
        if not dry:
            write_ticket_inbox(bucket, deduped)
        written[bucket] = deduped
    return written
