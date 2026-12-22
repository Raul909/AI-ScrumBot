"""Deterministic agile analytics -- the factual half of ScrumBot's brain.

LLMs are good at judgement and communication but unreliable at arithmetic and
at noticing what is *missing*. Everything quantitative -- sprint progress vs.
time, risk detection, WIP, flow metrics, velocity, backlog readiness, capacity
planning -- is computed here, in pure functions over the neutral domain model.
The agent calls these through tools and spends its intelligence on interpreting
the numbers and coaching the team, never on inventing them.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from enum import Enum
from statistics import median
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from scrumbot.core.models import (
    ItemState,
    ItemType,
    Priority,
    Sprint,
    WorkItem,
    days_since,
    utcnow,
)
from scrumbot.team import TeamProfile

_CONTAINER_TYPES = {ItemType.EPIC, ItemType.FEATURE}
_KANBAN_DONE_WINDOW_DAYS = 14
_FAR_PAST = datetime(1970, 1, 1, tzinfo=timezone.utc)
_FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"high": 0, "medium": 1, "low": 2}[self.value]


class Risk(BaseModel):
    kind: str
    severity: Severity
    title: str
    detail: str
    items: List[str] = Field(default_factory=list)
    suggestion: str = ""

    @property
    def fingerprint(self) -> str:
        """Stable identity used to avoid re-announcing the same risk."""
        return f"{self.kind}:{','.join(sorted(self.items))}"


class SprintSnapshot(BaseModel):
    scope: str
    sprint: Optional[Sprint] = None
    total: int = 0
    counts: Dict[str, int] = Field(default_factory=dict)
    uses_points: bool = False
    committed_points: float = 0
    completed_points: float = 0
    remaining_points: float = 0
    pct_complete: float = 0
    pct_time_elapsed: Optional[float] = None
    days_left: Optional[int] = None
    status: str = "unknown"  # on_track | at_risk | off_track | done | unknown
    forecast_pct: Optional[float] = None
    added_after_start: int = 0


class MemberLoad(BaseModel):
    name: str
    open_items: int = 0
    active: int = 0  # in progress + in review + blocked
    blocked: int = 0
    remaining_points: float = 0
    over_limit: bool = False
    items: List[str] = Field(default_factory=list)


class SprintReport(BaseModel):
    generated_at: datetime
    snapshot: SprintSnapshot
    health_score: int
    health_label: str
    risks: List[Risk] = Field(default_factory=list)
    workload: List[MemberLoad] = Field(default_factory=list)
    recently_done: List[str] = Field(default_factory=list)


# --- scope ----------------------------------------------------------------------


def active_sprint(sprints: Sequence[Sprint], now: Optional[datetime] = None) -> Optional[Sprint]:
    now = now or utcnow()
    explicit = [s for s in sprints if s.state == "active"]
    if explicit:
        return explicit[0]
    for sprint in sprints:
        if sprint.is_active_at(now):
            return sprint
    return None


def select_scope(
    items: Sequence[WorkItem],
    sprints: Sequence[Sprint],
    now: Optional[datetime] = None,
) -> Tuple[Optional[Sprint], List[WorkItem]]:
    """Return the active sprint (if any) and the work items in scope.

    With an active sprint the scope is its items. Without one (Kanban teams or
    trackers with no time-boxes) the scope is all open work plus anything
    finished in the last two weeks.
    """
    now = now or utcnow()
    sprint = active_sprint(sprints, now)
    work = [i for i in items if i.type not in _CONTAINER_TYPES]
    if sprint is not None:
        return sprint, [i for i in work if i.sprint_id == sprint.id]
    cutoff = now - timedelta(days=_KANBAN_DONE_WINDOW_DAYS)
    scope = [
        i for i in work if i.is_open or (i.done_at is not None and i.done_at >= cutoff)
    ]
    return None, scope


# --- snapshot -------------------------------------------------------------------


def sprint_snapshot(
    scope: Sequence[WorkItem], sprint: Optional[Sprint], now: Optional[datetime] = None
) -> SprintSnapshot:
    now = now or utcnow()
    counts = {state.value: 0 for state in ItemState}
    for item in scope:
        counts[item.state.value] += 1
    total = len(scope)
    done = counts[ItemState.DONE.value]

    uses_points = any(i.points for i in scope)
    committed = sum(i.points or 0 for i in scope)
    completed = sum(i.points or 0 for i in scope if i.state is ItemState.DONE)
    if uses_points and committed > 0:
        pct = completed / committed * 100
    else:
        pct = (done / total * 100) if total else 0.0

    snap = SprintSnapshot(
        scope=sprint.name if sprint else "Current work (no active sprint)",
        sprint=sprint,
        total=total,
        counts=counts,
        uses_points=uses_points,
        committed_points=round(committed, 1),
        completed_points=round(completed, 1),
        remaining_points=round(committed - completed, 1),
        pct_complete=round(pct, 1),
    )

    if sprint and sprint.start and sprint.end and sprint.end > sprint.start:
        span = (sprint.end - sprint.start).total_seconds()
        elapsed = min(max((now - sprint.start).total_seconds() / span, 0.0), 1.0) * 100
        snap.pct_time_elapsed = round(elapsed, 1)
        snap.days_left = max(0, math.ceil((sprint.end - now).total_seconds() / 86400))
        grace = sprint.start + timedelta(days=1)
        snap.added_after_start = sum(
            1 for i in scope if i.created_at is not None and i.created_at > grace
        )
        if elapsed >= 15:
            snap.forecast_pct = round(min(100.0, pct / elapsed * 100), 1)

    snap.status = _schedule_status(snap)
    return snap


def _schedule_status(snap: SprintSnapshot) -> str:
    if snap.total == 0:
        return "unknown"
    if snap.pct_complete >= 100:
        return "done"
    if snap.pct_time_elapsed is None:
        return "unknown"
    if snap.pct_time_elapsed < 15:
        return "on_track"  # too early to call
    variance = snap.pct_complete - snap.pct_time_elapsed
    if variance >= -10:
        return "on_track"
    if variance >= -25:
        return "at_risk"
    return "off_track"


# --- workload -------------------------------------------------------------------


def team_workload(scope: Sequence[WorkItem], team: TeamProfile) -> List[MemberLoad]:
    loads: Dict[str, MemberLoad] = {}
    for member in team.members:
        if member.delivers:
            loads[member.name] = MemberLoad(name=member.name)
    for item in scope:
        if not item.is_open or not item.assignee:
            continue
        name = team.canonical_name(item.assignee) or item.assignee
        load = loads.setdefault(name, MemberLoad(name=name))
        load.open_items += 1
        load.remaining_points += item.points or 0
        if item.state.is_active:
            load.active += 1
            load.items.append(item.ref)
        if item.state is ItemState.BLOCKED:
            load.blocked += 1
    for load in loads.values():
        load.over_limit = load.active > team.wip_limit_per_person
        load.remaining_points = round(load.remaining_points, 1)
    return sorted(loads.values(), key=lambda m: (-m.active, -m.open_items, m.name))


# --- risks ----------------------------------------------------------------------


def _refs(items: Iterable[WorkItem], limit: int = 8) -> List[str]:
    return [i.ref for i in items][:limit]


def detect_risks(
    snapshot: SprintSnapshot,
    scope: Sequence[WorkItem],
    workload: Sequence[MemberLoad],
    team: TeamProfile,
    now: Optional[datetime] = None,
) -> List[Risk]:
    """Find what a seasoned Scrum Master would raise at standup."""
    now = now or utcnow()
    risks: List[Risk] = []
    open_items = [i for i in scope if i.is_open]
    elapsed = snapshot.pct_time_elapsed

    if snapshot.status in ("off_track", "at_risk") and elapsed is not None:
        risks.append(
            Risk(
                kind="behind_schedule",
                severity=Severity.HIGH if snapshot.status == "off_track" else Severity.MEDIUM,
                title="Sprint is behind schedule",
                detail=(
                    f"{snapshot.pct_complete:.0f}% complete vs {elapsed:.0f}% of the time used"
                    + (f", {snapshot.days_left} day(s) left" if snapshot.days_left is not None else "")
                    + (
                        f"; on this pace ~{snapshot.forecast_pct:.0f}% will be done"
                        if snapshot.forecast_pct is not None
                        else ""
                    )
                    + "."
                ),
                suggestion=(
                    "Re-check the Sprint Goal with the Product Owner now, agree what can be "
                    "descoped, and swarm on the highest-value open items instead of starting "
                    "new ones."
                ),
            )
        )

    blocked = [i for i in open_items if i.state is ItemState.BLOCKED]
    if blocked:
        serious = (
            len(blocked) >= 2
            or any(i.priority in (Priority.CRITICAL, Priority.HIGH) for i in blocked)
            or any((days_since(i.updated_at, now) or 0) >= 2 for i in blocked)
        )
        risks.append(
            Risk(
                kind="blocked",
                severity=Severity.HIGH if serious else Severity.MEDIUM,
                title=f"{len(blocked)} blocked item(s)",
                detail=", ".join(f"{i.ref} ({i.assignee or 'unassigned'})" for i in blocked[:8]),
                items=_refs(blocked),
                suggestion=(
                    "Give every blocker an owner for unblocking today and escalate anything "
                    "blocked for more than a day; blocked work is the most expensive WIP."
                ),
            )
        )

    stale = [
        i
        for i in open_items
        if i.state in (ItemState.IN_PROGRESS, ItemState.IN_REVIEW)
        and (days_since(i.updated_at, now) or 0) >= team.stale_after_days
    ]
    if stale:
        worst = max(days_since(i.updated_at, now) or 0 for i in stale)
        risks.append(
            Risk(
                kind="stale",
                severity=Severity.HIGH if worst >= 2 * team.stale_after_days else Severity.MEDIUM,
                title=f"{len(stale)} item(s) in progress with no movement",
                detail=", ".join(
                    f"{i.ref} idle {days_since(i.updated_at, now)}d" for i in stale[:8]
                ),
                items=_refs(stale),
                suggestion=(
                    "Ask the assignees whether these are silently blocked, bigger than "
                    "expected, or abandoned -- then split, swarm or move them back."
                ),
            )
        )

    today = now.date()
    overdue = [i for i in open_items if i.due_date is not None and i.due_date < today]
    if overdue:
        risks.append(
            Risk(
                kind="overdue",
                severity=Severity.HIGH,
                title=f"{len(overdue)} item(s) past their due date",
                detail=", ".join(f"{i.ref} (due {i.due_date})" for i in overdue[:8]),
                items=_refs(overdue),
                suggestion="Confirm new dates with stakeholders now rather than letting them slip silently.",
            )
        )

    overloaded = [m for m in workload if m.over_limit]
    if overloaded:
        risks.append(
            Risk(
                kind="overload",
                severity=Severity.MEDIUM,
                title="WIP limit exceeded",
                detail=", ".join(
                    f"{m.name} has {m.active} active (limit {team.wip_limit_per_person})"
                    for m in overloaded
                ),
                items=[ref for m in overloaded for ref in m.items][:8],
                suggestion=(
                    "Stop starting, start finishing: help them close work before anything new "
                    "is pulled, and consider pairing or re-assigning."
                ),
            )
        )

    counts = snapshot.counts
    in_review = counts.get(ItemState.IN_REVIEW.value, 0)
    in_progress = counts.get(ItemState.IN_PROGRESS.value, 0)
    if in_review >= 3 and in_review > in_progress:
        reviewing = [i for i in open_items if i.state is ItemState.IN_REVIEW]
        risks.append(
            Risk(
                kind="review_bottleneck",
                severity=Severity.MEDIUM,
                title="Work is piling up in review",
                detail=f"{in_review} items waiting in review vs {in_progress} in progress.",
                items=_refs(reviewing),
                suggestion="Swarm on reviews before starting anything new and agree a review turnaround target.",
            )
        )

    done = counts.get(ItemState.DONE.value, 0)
    active = sum(1 for i in open_items if i.state.is_active)
    if elapsed is not None and elapsed >= 50 and active >= 4 and active >= 2 * max(done, 1):
        risks.append(
            Risk(
                kind="starting_not_finishing",
                severity=Severity.MEDIUM,
                title="Lots started, little finished",
                detail=f"{active} items in flight but only {done} done with {elapsed:.0f}% of the sprint gone.",
                suggestion="Limit work in progress: finish and get feedback on what is started before pulling more.",
            )
        )

    urgent_unassigned = [
        i
        for i in open_items
        if not i.assignee and i.priority in (Priority.CRITICAL, Priority.HIGH)
    ]
    if urgent_unassigned:
        risks.append(
            Risk(
                kind="unassigned_priority",
                severity=Severity.MEDIUM,
                title="High-priority work has no owner",
                detail=", ".join(f"{i.ref} ({i.priority.value})" for i in urgent_unassigned[:8]),
                items=_refs(urgent_unassigned),
                suggestion="Ask who can pick these up next; priority work without an owner tends to wait.",
            )
        )

    if snapshot.total and snapshot.added_after_start >= 2:
        ratio = snapshot.added_after_start / snapshot.total
        if ratio >= 0.2:
            risks.append(
                Risk(
                    kind="scope_creep",
                    severity=Severity.MEDIUM,
                    title="Scope grew after sprint start",
                    detail=f"{snapshot.added_after_start} of {snapshot.total} items were added after the sprint began ({ratio:.0%}).",
                    suggestion=(
                        "Make trade-offs explicit with the Product Owner: for each item added, "
                        "agree what comes out so the Sprint Goal stays reachable."
                    ),
                )
            )

    sprint = snapshot.sprint
    if sprint is not None and not sprint.goal.strip():
        risks.append(
            Risk(
                kind="no_sprint_goal",
                severity=Severity.LOW,
                title="The sprint has no Sprint Goal",
                detail=f"{sprint.name} has no goal recorded.",
                suggestion="Agree a one-sentence Sprint Goal; it is what lets the team make trade-offs on its own.",
            )
        )

    if snapshot.uses_points:
        unestimated = [
            i for i in open_items if i.points is None and i.type is not ItemType.SUBTASK
        ]
        if unestimated:
            risks.append(
                Risk(
                    kind="unestimated",
                    severity=Severity.LOW,
                    title=f"{len(unestimated)} item(s) in scope without an estimate",
                    detail=", ".join(i.ref for i in unestimated[:8]),
                    items=_refs(unestimated),
                    suggestion="Estimate them quickly as a team so the forecast reflects reality.",
                )
            )

    has_todo = counts.get(ItemState.TODO.value, 0) > 0
    idle = [m for m in workload if m.active == 0 and m.open_items == 0]
    if idle and has_todo and team.members:
        risks.append(
            Risk(
                kind="idle_capacity",
                severity=Severity.LOW,
                title="Available capacity",
                detail=", ".join(m.name for m in idle) + (" has" if len(idle) == 1 else " have") + " nothing in flight while work is waiting.",
                suggestion="Invite them to pair on blocked or in-review items first, then pull the next priority.",
            )
        )

    if (
        snapshot.days_left is not None
        and snapshot.days_left <= 1
        and snapshot.status != "done"
        and open_items
    ):
        risks.append(
            Risk(
                kind="sprint_ending",
                severity=Severity.LOW,
                title="Sprint ends within a day",
                detail=f"{len(open_items)} item(s) still open.",
                items=_refs(open_items),
                suggestion=(
                    "Prepare the Sprint Review demo, agree with the PO what returns to the "
                    "backlog, and book the retrospective."
                ),
            )
        )

    return sorted(risks, key=lambda r: (r.severity.rank, r.kind))


_PENALTY = {Severity.HIGH: 18, Severity.MEDIUM: 8, Severity.LOW: 3}


def health_score(risks: Sequence[Risk]) -> Tuple[int, str]:
    score = max(0, min(100, 100 - sum(_PENALTY[r.severity] for r in risks)))
    if score >= 80:
        label = "healthy"
    elif score >= 60:
        label = "needs attention"
    else:
        label = "at risk"
    return score, label


def build_report(
    items: Sequence[WorkItem],
    sprints: Sequence[Sprint],
    team: TeamProfile,
    now: Optional[datetime] = None,
) -> SprintReport:
    """Snapshot + risks + workload + health for the current scope."""
    now = now or utcnow()
    sprint, scope = select_scope(items, sprints, now)
    snapshot = sprint_snapshot(scope, sprint, now)
    workload = team_workload(scope, team)
    risks = detect_risks(snapshot, scope, workload, team, now)
    score, label = health_score(risks)
    yesterday = now - timedelta(days=1)
    recently_done = [
        i.ref for i in scope if i.state is ItemState.DONE and i.done_at and i.done_at >= yesterday
    ]
    return SprintReport(
        generated_at=now,
        snapshot=snapshot,
        health_score=score,
        health_label=label,
        risks=risks,
        workload=workload,
        recently_done=recently_done,
    )


# --- flow metrics -----------------------------------------------------------------


def _percentile(values: Sequence[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return round(ordered[index], 1)


def flow_metrics(
    items: Sequence[WorkItem], now: Optional[datetime] = None, window_days: int = 30
) -> Dict[str, object]:
    """Cycle time, lead time, throughput and ageing WIP (Kanban flow metrics)."""
    now = now or utcnow()
    since = now - timedelta(days=window_days)
    work = [i for i in items if i.type not in _CONTAINER_TYPES]
    finished = [i for i in work if i.done_at is not None and i.done_at >= since]

    cycle = [
        (i.done_at - i.started_at).total_seconds() / 86400
        for i in finished
        if i.started_at is not None and i.done_at is not None and i.done_at >= i.started_at
    ]
    lead = [
        (i.done_at - i.created_at).total_seconds() / 86400
        for i in finished
        if i.created_at is not None and i.done_at is not None and i.done_at >= i.created_at
    ]

    weeks = []
    for back in range(3, -1, -1):
        end = now - timedelta(days=7 * back)
        start = end - timedelta(days=7)
        weeks.append(sum(1 for i in finished if start < i.done_at <= end))  # type: ignore[operator]

    active = [i for i in work if i.state.is_active]

    def age(item: WorkItem) -> int:
        return days_since(item.started_at or item.created_at, now) or 0

    ageing = sorted(active, key=age, reverse=True)[:5]
    return {
        "window_days": window_days,
        "completed": len(finished),
        "cycle_time_days": {"median": round(median(cycle), 1) if cycle else None, "p85": _percentile(cycle, 85)},
        "lead_time_days": {"median": round(median(lead), 1) if lead else None, "p85": _percentile(lead, 85)},
        "throughput_per_week": weeks,
        "wip": len(active),
        "oldest_in_progress": [
            {"key": i.ref, "title": i.title, "age_days": age(i), "assignee": i.assignee or "unassigned"}
            for i in ageing
        ],
    }


def velocity(
    items: Sequence[WorkItem], sprints: Sequence[Sprint], last_n: int = 3
) -> Dict[str, object]:
    """Completed points (or item counts) for the most recent closed sprints."""
    closed = sorted(
        (s for s in sprints if s.state == "closed"),
        key=lambda s: s.end or s.start or _FAR_PAST,
        reverse=True,
    )[:last_n]
    uses_points = any(i.points for i in items)
    history = []
    for sprint in closed:
        done = [i for i in items if i.sprint_id == sprint.id and i.state is ItemState.DONE]
        value = sum(i.points or 0 for i in done) if uses_points else len(done)
        history.append({"sprint": sprint.name, "completed": round(value, 1)})
    values = [h["completed"] for h in history]
    return {
        "unit": "points" if uses_points else "items",
        "history": history,
        "average": round(sum(values) / len(values), 1) if values else None,
    }


# --- backlog & planning ----------------------------------------------------------

_ACCEPTANCE = re.compile(
    r"acceptance criteria|\bAC:|given .+ when .+ then|definition of done|- \[ \]",
    re.IGNORECASE | re.DOTALL,
)


def item_readiness(item: WorkItem, team: TeamProfile, now: Optional[datetime] = None) -> List[str]:
    """Return the refinement problems with ``item`` (empty list = ready)."""
    issues: List[str] = []
    if len(item.title.split()) < 3:
        issues.append("vague title")
    if not item.description.strip():
        issues.append("no description")
    elif item.type in (ItemType.STORY, ItemType.FEATURE) and not _ACCEPTANCE.search(item.description):
        issues.append("no acceptance criteria")
    if item.points is None:
        issues.append("not estimated")
    elif item.points > team.large_item_points:
        issues.append(f"too large ({item.points:g} pts) - split it")
    idle = days_since(item.updated_at or item.created_at, now)
    if idle is not None and idle >= 90:
        issues.append(f"untouched for {idle} days - still needed?")
    return issues


def _backlog(items: Sequence[WorkItem], active_sprint_id: Optional[str]) -> List[WorkItem]:
    backlog = [
        i
        for i in items
        if i.is_open
        and i.type not in (ItemType.EPIC, ItemType.SUBTASK)
        and (active_sprint_id is None or i.sprint_id != active_sprint_id)
    ]
    return sorted(
        backlog,
        key=lambda i: (i.priority.rank, i.created_at or _FAR_FUTURE),
    )


def backlog_readiness(
    items: Sequence[WorkItem],
    sprints: Sequence[Sprint],
    team: TeamProfile,
    limit: int = 15,
    now: Optional[datetime] = None,
) -> Dict[str, object]:
    """Which top backlog items are ready for planning, and what the rest need."""
    now = now or utcnow()
    sprint = active_sprint(sprints, now)
    backlog = _backlog(items, sprint.id if sprint else None)
    reviewed = []
    ready = 0
    for item in backlog:
        issues = item_readiness(item, team, now)
        if not issues:
            ready += 1
        reviewed.append((item, issues))
    return {
        "backlog_size": len(backlog),
        "ready": ready,
        "needs_refinement": len(backlog) - ready,
        "top_items": [
            {**item.brief(now), "ready": not issues, "issues": issues}
            for item, issues in reviewed[:limit]
        ],
    }


def suggest_sprint_plan(
    items: Sequence[WorkItem],
    sprints: Sequence[Sprint],
    team: TeamProfile,
    capacity_points: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Dict[str, object]:
    """Propose a capacity-based selection for the next sprint.

    Capacity comes from an explicit number or from recent velocity, scaled by the
    team's availability (member capacity). Unestimated, blocked and oversized
    items are surfaced for refinement instead of being silently planned.
    """
    now = now or utcnow()
    current = active_sprint(sprints, now)
    vel = velocity(items, sprints)
    developers = [m for m in team.members if m.is_developer]
    availability = (
        round(sum(m.capacity for m in developers) / len(developers), 2) if developers else 1.0
    )

    if capacity_points is not None:
        target, basis = capacity_points, f"{capacity_points:g} points given"
    elif vel["average"] is not None and vel["unit"] == "points":
        target = round(float(vel["average"]) * availability, 1)  # type: ignore[arg-type]
        basis = f"average velocity {vel['average']} pts x availability {availability:.0%}"
    else:
        target, basis = None, "no velocity history - agree capacity with the team"

    selected: List[WorkItem] = []
    stretch: List[WorkItem] = []
    needs_estimate: List[WorkItem] = []
    needs_split: List[WorkItem] = []
    total = 0.0
    for item in _backlog(items, current.id if current else None):
        if item.state is ItemState.BLOCKED:
            continue
        if item.points is None:
            needs_estimate.append(item)
            continue
        if item.points > team.large_item_points:
            needs_split.append(item)
            continue
        if target is None or total + item.points <= target:
            if target is not None or len(selected) < 10:
                selected.append(item)
                total += item.points
                continue
        if len(stretch) < 3:
            stretch.append(item)

    return {
        "capacity_target": target,
        "basis": basis,
        "velocity": vel,
        "selected": [i.brief(now) for i in selected],
        "selected_points": round(total, 1),
        "stretch": [i.brief(now) for i in stretch],
        "needs_estimate": [i.ref for i in needs_estimate[:10]],
        "needs_split": [i.ref for i in needs_split[:10]],
        "note": (
            "Selection is ordered by priority. Confirm the Sprint Goal first, then let the "
            "Developers adjust; leave slack for unplanned work."
        ),
    }
