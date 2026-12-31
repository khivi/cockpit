from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from cockpit.lib.cmux import (
    REVIEW_GROUP_ICON,
    SNOOZE_GROUP_ICON,
    STACK_GROUP_ICON,
    WorkspaceGroup,
    fold_anchor_cwd,
)
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.nudges import NudgePref
from cockpit.orchestrators import cycle
from cockpit.orchestrators.cycle import RepoCycle, ReviewFolds

REPO = Path("/nonexistent-cockpit-prop/repo")
FOREIGN = ("workspace:90", "workspace:91")
ICONS = ("", STACK_GROUP_ICON, REVIEW_GROUP_ICON, SNOOZE_GROUP_ICON)
VERBS = (
    "list_workspace_groups",
    "create_workspace_group",
    "rename_workspace_group",
    "rename_group_anchor",
    "add_to_workspace_group",
    "remove_from_workspace_group",
    "ungroup_workspaces",
    "cmux_close_workspace_best_effort",
    "move_workspace_group_to_end",
)
MARKER, HOME, ELSEWHERE = "marker", "home", "elsewhere"

# Example counts come from the active profile (`tests/conftest.py`).
PROPERTY_SETTINGS = settings(suppress_health_check=[HealthCheck.too_slow])


@dataclass(frozen=True)
class PRSpec:
    number: int
    base: str
    mine: bool = False
    snoozed: bool = False
    workspace: bool = True


@dataclass(frozen=True)
class GroupSpec:
    members: tuple[str, ...]
    icon: str = ""
    name: str = ""
    anchor: str = ""  # "" means a dedicated anchor workspace of its own
    anchor_cwd: str = MARKER


@dataclass(frozen=True)
class FleetSpec:
    """An immutable fleet + sidebar, so `@example` can pin one: the reconcile
    mutates the objects `build` makes from it."""

    prs: tuple[PRSpec, ...]
    groups: tuple[GroupSpec, ...] = ()
    foreign_cwds: tuple[str, str] = (ELSEWHERE, ELSEWHERE)


@dataclass
class FakeSidebar:
    """Deterministic in-memory cmux: one group per workspace, groups in sidebar
    order. A closed workspace leaves its group (unverified). Real cmux either
    moves or refuses a workspace added while grouped elsewhere; `refuse_grouped`
    picks which, and each property runs both."""

    groups: dict[str, dict] = field(default_factory=dict)
    anchor_names: dict[str, str] = field(default_factory=dict)
    closed: list[str] = field(default_factory=list)
    cwds: dict[str, Path] = field(default_factory=dict)
    counter: itertools.count = field(default_factory=lambda: itertools.count(100))
    refuse_grouped: bool = False

    def _grouped(self, ref: str) -> bool:
        return any(ref in g["members"] for g in self.groups.values())

    def _detach(self, ref: str) -> None:
        for g in self.groups.values():
            if ref in g["members"]:
                g["members"].remove(ref)

    def _view(self, ref: str) -> WorkspaceGroup:
        g = self.groups[ref]
        return WorkspaceGroup(
            ref=ref,
            name=g["name"],
            anchor=g["anchor"],
            members=tuple(g["members"]),
            icon=g["icon"],
        )

    def list_workspace_groups(self) -> list[WorkspaceGroup]:
        return [self._view(r) for r in self.groups]

    def create_workspace_group(self, name, refs, *, icon="", collapsed=False):
        if self.refuse_grouped:
            refs = [r for r in refs if not self._grouped(r)]
            if not refs:
                return None
        n = next(self.counter)
        for ref in refs:
            self._detach(ref)
        ref = f"workspace_group:{n}"
        anchor = f"workspace:anchor-{n}"
        self.groups[ref] = {
            "name": name,
            "anchor": anchor,
            "members": list(refs),
            "icon": icon,
        }
        self.anchor_names[anchor] = name
        self.cwds[anchor] = fold_anchor_cwd()
        return self._view(ref)

    def rename_workspace_group(self, group_ref, name):
        self.groups[group_ref]["name"] = name

    def rename_group_anchor(self, anchor, name):
        self.anchor_names[anchor] = name

    def add_to_workspace_group(self, group_ref, ref):
        if self.refuse_grouped and self._grouped(ref):
            return
        self._detach(ref)
        self.groups[group_ref]["members"].append(ref)

    def remove_from_workspace_group(self, ref):
        self._detach(ref)

    def ungroup_workspaces(self, group_ref):
        self.groups.pop(group_ref, None)

    def cmux_close_workspace_best_effort(self, ref):
        self._detach(ref)
        self.cwds.pop(ref, None)
        self.closed.append(ref)
        return True

    def move_workspace_group_to_end(self, group_ref):
        self.groups[group_ref] = self.groups.pop(group_ref)

    def snapshot(self):
        return (
            [
                (r, {**g, "members": tuple(g["members"])})
                for r, g in self.groups.items()
            ],
            dict(self.anchor_names),
            tuple(self.closed),
        )


def _cwd(kind: str) -> Path:
    return {MARKER: fold_anchor_cwd(), HOME: Path.home()}.get(kind, Path("/elsewhere"))


def build(spec: FleetSpec) -> tuple[RepoCycle, set[str], FakeSidebar]:
    prs, wts, tracked, cwds, prefs = [], [], {}, {}, {}
    for p in spec.prs:
        branch = f"khivi/b{p.number}"
        pr = PR(
            number=p.number,
            title=f"t{p.number}",
            branch=branch,
            url=f"u{p.number}",
            author="me" if p.mine else "other",
            is_draft=False,
            review_decision="",
            mergeable="MERGEABLE",
            ci="",
            unaddressed=0,
            total_from_others=0,
            base=p.base,
            mine=p.mine,
        )
        prs.append(pr)
        if p.snoozed:
            prefs[p.number] = NudgePref(snoozed=True, wake_on="0|")
        wt = Worktree(path=REPO / f"wt-{p.number}", branch=branch)
        wts.append(wt)
        if p.workspace:
            ref = f"workspace:{p.number}"
            tracked[ref] = (pr, wt)
            cwds[ref] = wt.path
    for ref, kind in zip(FOREIGN, spec.foreign_cwds, strict=True):
        cwds[ref] = _cwd(kind)
    sidebar = FakeSidebar(cwds=cwds)
    for g, gs in enumerate(spec.groups):
        anchor = gs.anchor or f"workspace:anchor-{g}"
        if not gs.anchor:
            cwds[anchor] = _cwd(gs.anchor_cwd)
        sidebar.groups[f"workspace_group:{g}"] = {
            "name": gs.name,
            "anchor": anchor,
            "members": [m for m in gs.members if m in cwds],
            "icon": gs.icon,
        }
    ctx = RepoCycle(
        cfg={},
        repo_path=REPO,
        owner="o",
        name="r",
        self_user="me",
        wts=wts,
        prs=prs,
        tracked=tracked,
        names={},
        cwds=cwds,
        merged_branches={},
        merged_branches_deep={},
        pill_state={},
        dry=False,
        headless=False,
        prefs=prefs,
        repo_entry={"name": "r"},
    )
    return ctx, set(tracked) | set(FOREIGN), sidebar


@st.composite
def fleet_specs(draw) -> FleetSpec:
    # Biased toward contention: most PRs stack on an earlier one, most have a
    # workspace, and most refs start in some group, so one pass often places a
    # ref that another group still lists.
    n = draw(st.integers(min_value=2, max_value=8))
    prs = []
    for i in range(1, n + 1):
        earlier = [f"khivi/b{j}" for j in range(1, i)]
        stacked = bool(earlier) and draw(st.integers(0, 2)) > 0
        prs.append(
            PRSpec(
                number=i,
                base=draw(st.sampled_from(earlier)) if stacked else "main",
                mine=draw(st.booleans()),
                snoozed=draw(st.booleans()),
                workspace=draw(st.integers(0, 7)) > 0,
            )
        )
    refs = [f"workspace:{p.number}" for p in prs if p.workspace] + list(FOREIGN)
    n_groups = draw(st.integers(1, 4))
    slots: list[list[str]] = [[] for _ in range(n_groups)]
    for ref in refs:
        slot = draw(st.integers(-1, n_groups - 1))
        if slot >= 0:
            slots[slot].append(ref)
    groups = tuple(
        GroupSpec(
            members=tuple(members),
            icon=draw(st.sampled_from(ICONS)),
            name=draw(st.sampled_from(["", "stale (9)", "x"])),
            anchor=draw(st.sampled_from(["", "", *refs])),
            anchor_cwd=draw(st.sampled_from([MARKER, HOME])),
        )
        for members in slots
    )
    foreign = draw(st.tuples(*[st.sampled_from([ELSEWHERE, HOME])] * 2))
    return FleetSpec(prs=tuple(prs), groups=groups, foreign_cwds=foreign)


def _with_fake(sidebar, run):
    patches = [patch.object(cycle, v, getattr(sidebar, v)) for v in VERBS]
    for p in patches:
        p.start()
    try:
        run()
    finally:
        for p in reversed(patches):
            p.stop()


def _user_workspaces_closed(sidebar, start_cwds):
    """Closed refs that were not cockpit anchors; refs born mid-run are ours."""
    mark = fold_anchor_cwd()
    return [r for r in sidebar.closed if start_cwds.get(r, mark) != mark]


# A user's workspace in $HOME heads a hand-made group. Dissolving the group
# closed that workspace and emptied the stack group it also sat in.
USER_ANCHOR = FleetSpec(
    prs=(PRSpec(1, "main", mine=True),),
    groups=(
        GroupSpec(members=("workspace:91",), icon=STACK_GROUP_ICON),
        GroupSpec(members=("workspace:1",), anchor="workspace:91"),
    ),
    foreign_cwds=(ELSEWHERE, HOME),
)
# Chains 1→6 and 3→4, with 1 still in 3/4's old group. Adding 1 to 6's group,
# then cleaning the stale read of the old group, pulled 1 straight back out.
STACK_STALE_REMOVE = FleetSpec(
    prs=(
        PRSpec(1, "main"),
        PRSpec(3, "main"),
        PRSpec(4, "khivi/b3"),
        PRSpec(6, "khivi/b1"),
    ),
    groups=(
        GroupSpec(members=("workspace:1", "workspace:3", "workspace:4", *FOREIGN)),
        GroupSpec(members=("workspace:6",)),
    ),
)
# Unread review 2 sits in the snoozed fold beside 5. The reviews fold claimed 2,
# then the snoozed cleanup removed it again, leaving an empty header.
FOLD_STALE_REMOVE = FleetSpec(
    prs=(PRSpec(2, "main"), PRSpec(5, "main", snoozed=True)),
    groups=(
        GroupSpec(
            members=("workspace:2", "workspace:5", *FOREIGN), icon=SNOOZE_GROUP_ICON
        ),
    ),
)


@pytest.mark.covers("folds.reconcile-idempotent~1")
@pytest.mark.covers("folds.dissolve-spares-user-workspace~1")
@pytest.mark.covers("folds.remove-before-place~1")
# Searched harder: at the profile's count it once missed the stale-remove bug.
@settings(PROPERTY_SETTINGS, max_examples=settings.default.max_examples * 5 // 2)
@given(fleet_specs(), st.booleans(), st.booleans())
@example(spec=USER_ANCHOR, use_folds=False, refuse=False)
@example(spec=STACK_STALE_REMOVE, use_folds=False, refuse=False)
@example(spec=STACK_STALE_REMOVE, use_folds=False, refuse=True)
def test_reconcile_sidebar_groups_is_idempotent(spec, use_folds, refuse):
    ctx, keep_refs, sidebar = build(spec)
    sidebar.refuse_grouped = refuse
    start_cwds = dict(ctx.cwds)

    def step():
        _with_fake(
            sidebar,
            lambda: cycle._reconcile_sidebar_groups(
                ctx, keep_refs, ReviewFolds() if use_folds else None
            ),
        )

    step()
    once = sidebar.snapshot()
    step()
    assert sidebar.snapshot() == once
    assert _user_workspaces_closed(sidebar, start_cwds) == []


@pytest.mark.covers("folds.reconcile-idempotent~1")
@pytest.mark.covers("folds.dissolve-spares-user-workspace~1")
@pytest.mark.covers("folds.remove-before-place~1")
@PROPERTY_SETTINGS
@given(fleet_specs(), st.booleans())
@example(spec=FOLD_STALE_REMOVE, refuse=False)
@example(spec=FOLD_STALE_REMOVE, refuse=True)
def test_stack_then_trailing_fold_reconcile_is_idempotent(spec, refuse):
    ctx, keep_refs, sidebar = build(spec)
    sidebar.refuse_grouped = refuse
    start_cwds = dict(ctx.cwds)
    pill_state: dict = {}

    def step():
        folds = ReviewFolds()

        def run():
            cycle._reconcile_sidebar_groups(ctx, keep_refs, folds)
            cycle._reconcile_review_groups(folds, dry=False, pill_state=pill_state)

        _with_fake(sidebar, run)

    step()
    once = (sidebar.snapshot(), dict(pill_state))
    step()
    assert (sidebar.snapshot(), dict(pill_state)) == once
    assert _user_workspaces_closed(sidebar, start_cwds) == []
