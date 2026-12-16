from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.css.query import NoMatches
from textual.markup import escape
from textual.reactive import reactive
from textual.widgets import Static

from cockpit.lib.colors import CMUX_COLOR_ANSI

# Out-of-band values of a *_remaining reactive; any non-negative int is a countdown in seconds.
WAITING = -3
OFF = -2
RUNNING = -1

SLOW_GLYPH = "🐢"
FAST_GLYPH = "🐇"

_SLOW_DESC = (
    f"{SLOW_GLYPH} Slow tick: full reconcile — fetches PRs from GitHub and "
    "rebuilds the PR cache and git-state cells."
)
_FAST_DESC = (
    f"{FAST_GLYPH} Fast tick: network-free republish of the already-cached "
    "git state and PR data from disk."
)


def _fmt(seconds: int) -> str:
    named = {WAITING: "waiting", OFF: "off", RUNNING: "running…"}
    return named.get(seconds) or f"{seconds // 60}:{seconds % 60:02d}"


def build_tooltip(slow_remaining: int, fast_remaining: int) -> str:
    notes = {
        WAITING: "is waiting on the tick lock — the other tick is currently running.",
        OFF: "is disabled.",
        RUNNING: "is running right now.",
    }
    lines = [_SLOW_DESC, _FAST_DESC]
    for label, seconds in (("slow", slow_remaining), ("fast", fast_remaining)):
        if seconds in notes:
            lines.append(f"The {label} tick {notes[seconds]}")
    return "\n".join(lines)


def repo_text(repo_name: str, repo_color: str | None) -> Text:
    if not repo_name:
        return Text("")
    colorizer = CMUX_COLOR_ANSI.get(repo_color or "")
    name = Text(repo_name) if colorizer is None else Text.from_ansi(colorizer(repo_name))
    name.stylize("bold")
    return Text.assemble(("▪ ", "dim"), name)


def brand_text(version_text: str, url: str) -> Text:
    text = Text(f"cockpit {version_text}".strip(), style="dim")
    if url:
        text.stylize(f"link {url}")
    return text


def failures_label(n: int) -> str:
    return f"{n} spawn{'s' if n != 1 else ''} failed"


def status_text(slow_remaining: int, fast_remaining: int, slow_step: str = "") -> str:
    if slow_remaining == RUNNING and slow_step:
        text = f"{SLOW_GLYPH} {escape(slow_step)}"
    else:
        text = f"{SLOW_GLYPH} {_fmt(slow_remaining)}"
    if fast_remaining != OFF:
        text += f"   {FAST_GLYPH} {_fmt(fast_remaining)}"
    return text


class HeaderBar(Horizontal):
    DEFAULT_CSS = """
    HeaderBar {
        height: 1;
        background: $boost;
        color: $text;
    }
    HeaderBar > #header-brand {
        width: auto;
        content-align: left middle;
        padding-left: 1;
        padding-right: 2;
    }
    /* The only segment whose width changes with the cursor, so it takes 1fr and
       everything right of it stays anchored. */
    HeaderBar > #header-repo {
        width: 1fr;
        content-align: left middle;
    }
    HeaderBar > #header-failures {
        width: auto;
        content-align: right middle;
        padding-right: 2;
        link-color: $text-muted;
        link-style: none;
    }
    HeaderBar > #header-status {
        width: auto;
        content-align: right middle;
        padding-right: 2;
    }
    HeaderBar > #header-menu {
        width: auto;
        content-align: right middle;
        padding-right: 1;
        link-color: $text-muted;
        link-style: none;
    }
    """

    # Single-cell glyph on purpose: ☰ measures 2 cells but draws 1.
    MENU_LABEL = "≡ Menu"
    MENU_TOOLTIP = (
        "Output log, show/edit config, theme, and the feature guide.\n"
        "Click, or press ctrl+p."
    )
    REPO_TOOLTIP = (
        "The repo owning the highlighted row — the same name and colour as its\n"
        "group header, kept on screen once the header has scrolled away."
    )
    FAILURES_TOOLTIP = (
        "Background spawns that failed -- those PRs have no worktree, so no row.\n"
        "Click, or press F, for the error."
    )
    BRAND_TOOLTIP = (
        "The cockpit version this process is running.\n"
        "Opens the release notes; updates ship through brew, not from here."
    )

    version_text: reactive[str] = reactive("")
    version_url: reactive[str] = reactive("")
    slow_remaining: reactive[int] = reactive(0)
    fast_remaining: reactive[int] = reactive(OFF)
    slow_step: reactive[str] = reactive("")
    repo_name: reactive[str] = reactive("")
    repo_color: reactive[str | None] = reactive(None)
    spawn_failures: reactive[int] = reactive(0)

    def compose(self) -> ComposeResult:
        yield Static("", id="header-brand")
        yield Static("", id="header-repo")
        yield Static("", id="header-failures")
        yield Static("", id="header-status")
        yield Static(f"[@click=app.command_palette]{self.MENU_LABEL}[/]", id="header-menu")

    def on_mount(self) -> None:
        self._sync_tooltip()
        for sel, tip in (
            ("#header-menu", self.MENU_TOOLTIP),
            ("#header-repo", self.REPO_TOOLTIP),
            ("#header-brand", self.BRAND_TOOLTIP),
            ("#header-failures", self.FAILURES_TOOLTIP),
        ):
            self.query_one(sel, Static).tooltip = tip
        self._repaint()
        self._repaint_repo()
        self._repaint_brand()
        self._repaint_failures()

    def watch_spawn_failures(self, spawn_failures: int) -> None:
        self._repaint_failures()

    def watch_version_text(self, version_text: str) -> None:
        self._repaint_brand()

    def watch_version_url(self, version_url: str) -> None:
        self._repaint_brand()

    def watch_slow_remaining(self, slow_remaining: int) -> None:
        self._sync_tooltip()
        self._repaint()

    def watch_fast_remaining(self, fast_remaining: int) -> None:
        self._sync_tooltip()
        self._repaint()

    def watch_slow_step(self, slow_step: str) -> None:
        self._repaint()

    def watch_repo_name(self, repo_name: str) -> None:
        self._repaint_repo()

    def watch_repo_color(self, repo_color: str | None) -> None:
        self._repaint_repo()

    def _sync_tooltip(self) -> None:
        self.tooltip = build_tooltip(self.slow_remaining, self.fast_remaining)

    def _paint(self, selector: str, content: object) -> None:
        # Watchers fire before compose and after teardown; ask for the child, not is_mounted.
        try:
            cell = self.query_one(selector, Static)
        except NoMatches:
            return
        cell.update(content)

    def _repaint_repo(self) -> None:
        self._paint("#header-repo", repo_text(self.repo_name, self.repo_color))

    def _repaint_failures(self) -> None:
        n = self.spawn_failures
        try:
            self.query_one("#header-failures", Static).display = n > 0
        except NoMatches:
            return
        self._paint(
            "#header-failures",
            f"[@click=app.spawn_failures]{failures_label(n)}[/]" if n > 0 else "",
        )

    def _repaint_brand(self) -> None:
        self._paint("#header-brand", brand_text(self.version_text, self.version_url))

    def _repaint(self) -> None:
        self._paint(
            "#header-status",
            status_text(self.slow_remaining, self.fast_remaining, self.slow_step),
        )
