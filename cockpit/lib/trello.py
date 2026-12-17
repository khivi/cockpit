"""Trello REST v1 helpers; every call degrades to None/False/empty instead of raising."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

TRELLO_API_KEY_ENV = "TRELLO_API_KEY"
TRELLO_API_TOKEN_ENV = "TRELLO_API_TOKEN"  # noqa: S105

CONFIG_FIELDS: tuple[tuple[str, str], ...] = (
    ("board", "str_or_str_list"),
    ("label", "str_or_str_list"),
    ("dev_done", "str"),
    ("merge_done", "str"),
    ("key_env", "str"),
    ("token_env", "str"),
)

# Short links are case-sensitive; never re-case them.
_SHORT = r"[A-Za-z0-9]+"
TRELLO_CARD_URL_RE = re.compile(rf"https?://trello\.com/c/({_SHORT})", re.IGNORECASE)
TRELLO_FOOTER_RE = re.compile(
    rf"^Trello:\s*\[[^\]]*\]\(\s*(https?://trello\.com/c/{_SHORT}[^)\s]*)\s*\)",
    re.MULTILINE | re.IGNORECASE,
)

_TIMEOUT_SECONDS = 10
_API_BASE = "https://api.trello.com/1"


def card_short_link(url: str) -> str | None:
    m = TRELLO_CARD_URL_RE.search(url)
    return m.group(1) if m else None


def trello_seed(url: str) -> str:
    sl = card_short_link(url)
    return sl.lower() if sl else url.split("?", 1)[0].split("#", 1)[0]


def parse_trello_footer_links(body: str) -> list[tuple[str, str]]:
    if not body:
        return []
    out: dict[str, str] = {}
    for url in TRELLO_FOOTER_RE.findall(body):
        sl = card_short_link(url)
        if sl:
            out.setdefault(sl, url)
    return list(out.items())


def parse_trello_footers(body: str) -> list[str]:
    return [sl for sl, _ in parse_trello_footer_links(body)]


def _creds(key=None, token=None):
    if key is None:
        key = os.environ.get(TRELLO_API_KEY_ENV)
    if token is None:
        token = os.environ.get(TRELLO_API_TOKEN_ENV)
    return (key, token) if key and token else None


def _request(method, path, *, key, token, params=None) -> object | None:
    """Parsed JSON (dict or list), {} for an empty body, None on any failure."""
    q = {**(params or {}), "key": key, "token": token}
    req = urllib.request.Request(  # noqa: S310
        f"{_API_BASE}{path}?{urllib.parse.urlencode(q)}",
        headers={"Accept": "application/json"},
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
        result: object = json.loads(text)
        return result
    except ValueError:
        return None


def _call(key, token, method, path, **params):
    """Request with resolved creds; None when creds are unset or the call fails."""
    creds = _creds(key, token)
    if not creds:
        return None
    return _request(method, path, key=creds[0], token=creds[1], params=params)


def _card_dict(short_link, key, token, **params):
    """The card as a dict, or None (also for unset creds/short link)."""
    data = short_link and _call(key, token, "GET", f"/cards/{short_link}", **params)
    return data if isinstance(data, dict) else None


def _per_card(
    short_links: list[str], key, token, pick, **params
) -> dict[str, str | None]:
    out: dict[str, str | None] = dict.fromkeys(short_links)
    if not _creds(key, token):
        return out
    for sl in out:
        data = _card_dict(sl, key, token, **params)
        if data is not None:
            out[sl] = pick(data) or None
    return out


def fetch_card_lists(
    short_links: list[str], *, key: str | None = None, token: str | None = None
) -> dict[str, str | None]:
    return _per_card(
        short_links,
        key,
        token,
        lambda d: (d.get("list") or {}).get("name"),
        fields="id",
        list="true",
    )


def fetch_card_handles(
    short_links: list[str], *, key: str | None = None, token: str | None = None
) -> dict[str, str | None]:
    """`#<idShort>` (board-scoped card number), falling back to the card name."""
    return _per_card(
        short_links,
        key,
        token,
        lambda d: f"#{d['idShort']}" if d.get("idShort") else d.get("name"),
        fields="name,idShort",
    )


def _board_and_list_names(key, token):
    """`({board_id: (name, closed)}, {list_id: name})`, or None.

    /members/me/cards ignores board/list expansions, so names come from one boards call.
    filter=all so archived boards/lists still resolve; callers drop closed boards.
    """
    data = _request(
        "GET",
        "/members/me/boards",
        key=key,
        token=token,
        params={
            "filter": "all",
            "fields": "name,closed",
            "lists": "all",
            "list_fields": "name",
        },
    )
    if not isinstance(data, list):
        return None
    boards: dict[str, tuple[str, bool]] = {}
    lists: dict[str, str] = {}
    for board in data:
        if not isinstance(board, dict):
            continue
        if bid := str(board.get("id") or ""):
            boards[bid] = (str(board.get("name") or ""), bool(board.get("closed")))
        for entry in board.get("lists") or []:
            if isinstance(entry, dict) and entry.get("id"):
                lists[str(entry["id"])] = str(entry.get("name") or "")
    return boards, lists


def fetch_my_open(
    boards: list[str] | None = None,
    *,
    key: str | None = None,
    token: str | None = None,
) -> list[dict[str, str]] | None:
    """None = API failure; [] = nothing (also for unset creds). Cards on archived
    boards are dropped; `boards` filters by casefolded name client-side."""
    creds = _creds(key, token)
    if not creds:
        return []
    data = _request(
        "GET",
        "/members/me/cards",
        key=creds[0],
        token=creds[1],
        params={
            "filter": "open",
            "fields": "name,idShort,shortLink,shortUrl,dateLastActivity,idList,idBoard",
        },
    )
    if not isinstance(data, list):
        return None
    names = _board_and_list_names(*creds)
    if names is None:
        return None
    board_names, list_names = names
    wanted = {b.casefold() for b in (boards or []) if b}
    out = []
    for card in data:
        if not isinstance(card, dict) or not card.get("shortLink"):
            continue
        board, closed = board_names.get(str(card.get("idBoard") or ""), ("", False))
        if closed or (wanted and board.casefold() not in wanted):
            continue
        number = card.get("idShort")
        out.append(
            {
                "id": str(card["shortLink"]),
                "team": board,
                "title": str(card.get("name") or ""),
                "state": list_names.get(str(card.get("idList") or ""), ""),
                "url": str(card.get("shortUrl") or ""),
                "updated_at": str(card.get("dateLastActivity") or ""),
                "handle": f"#{number}" if number else "",
            }
        )
    out.sort(key=lambda c: c["updated_at"], reverse=True)
    return out


def fetch_card_board(
    short_link: str, *, key: str | None = None, token: str | None = None
) -> str | None:
    data = _card_dict(
        short_link, key, token, fields="id", board="true", board_fields="name"
    )
    return ((data or {}).get("board") or {}).get("name") or None


def fetch_card_labels(
    short_link: str, *, key: str | None = None, token: str | None = None
) -> list[str] | None:
    """None = couldn't ask; [] = a real unlabelled card. Nameless labels are dropped."""
    data = _card_dict(short_link, key, token, fields="id", labels="true")
    labels = (data or {}).get("labels")
    if not isinstance(labels, list):
        return None
    return [n for lb in labels if (n := str((lb or {}).get("name") or "").strip())]


def fetch_myself(*, key: str | None = None, token: str | None = None) -> str | None:
    data = _call(key, token, "GET", "/members/me", fields="id")
    return data.get("id") or None if isinstance(data, dict) else None


def verify_boards(
    boards: list[str], *, key: str | None = None, token: str | None = None
) -> list[str] | None:
    wanted = [b for b in boards if b]
    if not wanted:
        return []
    creds = _creds(key, token)
    names = creds and _board_and_list_names(*creds)
    if not names:
        return None
    open_boards = {n.casefold() for n, closed in names[0].values() if n and not closed}
    return [b for b in wanted if b.casefold() in open_boards]


def fetch_card_meta(
    short_link: str, *, key: str | None = None, token: str | None = None
) -> dict | None:
    data = _card_dict(short_link, key, token, fields="idBoard,idMembers", list="true")
    if not data:
        return None
    return {
        "list": (data.get("list") or {}).get("name"),
        "board": data.get("idBoard"),
        "members": list(data.get("idMembers") or []),
    }


def move_card(
    short_link: str,
    target_list: str,
    *,
    key: str | None = None,
    token: str | None = None,
) -> bool:
    """Resolve the card's board, find the list named `target_list` (casefolded), PUT idList."""
    if not target_list:
        return False
    card = _card_dict(short_link, key, token, fields="idBoard")
    board = (card or {}).get("idBoard")
    if not board:
        return False
    lists = _call(key, token, "GET", f"/boards/{board}/lists", fields="name")
    want = target_list.casefold()
    target_id = next(
        (
            lst.get("id")
            for lst in lists
            if isinstance(lists, list)
            if (lst.get("name") or "").casefold() == want
        ),
        None,
    )
    if not target_id:
        return False
    res = _call(key, token, "PUT", f"/cards/{short_link}", idList=target_id)
    return res is not None
