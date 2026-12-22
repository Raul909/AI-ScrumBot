"""Deterministic analytics: the numbers the brain reasons over must be right."""
from __future__ import annotations

from datetime import timedelta

from scrumbot.core import analytics
from scrumbot.core.analytics import Severity
from scrumbot.core.models import ItemState, ItemType, Priority, Sprint, WorkItem
from tests.conftest import NOW


def _sprint(days_in: float = 7, length: int = 14, **kw) -> Sprint:
    start = NOW - timedelta(days=days_in)
    return Sprint(id="s1", name="Sprint 1", goal=kw.pop("goal", "Ship it"), state="active",
                  start=start, end=start + timedelta(days=length), **kw)


def _item(n: int, state: ItemState = ItemState.TODO, **kw) -> WorkItem:
    kw.setdefault("sprint_id", "s1")
    kw.setdefault("points", 3)
    kw.setdefault("created_at", NOW - timedelta(days=10))
    kw.setdefault("updated_at", NOW - timedelta(hours=2))
    return WorkItem(id=str(n), key=f"T-{n}", title=f"Build feature number {n}", state=state, **kw)


def test_snapshot_progress_vs_time() -> None:
    sprint = _sprint(days_in=7)
    scope = [_item(1, ItemState.DONE, points=5), _item(2, points=5), _item(3, points=10)]
    snap = analytics.sprint_snapshot(scope, sprint, NOW)
    assert snap.committed_points == 20
    assert snap.completed_points == 5
    assert snap.pct_complete == 25.0
    assert snap.pct_time_elapsed == 50.0
    assert snap.days_left == 7
    assert snap.status == "at_risk"  # 25 points behind the clock
    assert snap.forecast_pct == 50.0
    late = analytics.sprint_snapshot(scope, _sprint(days_in=10), NOW)
    assert late.status == "off_track"


def test_snapshot_too_early_to_call() -> None:
    snap = analytics.sprint_snapshot([_item(1)], _sprint(days_in=1), NOW)
    assert snap.status == "on_track"


def test_kanban_scope_without_sprints() -> None:
    old_done = _item(1, ItemState.DONE, sprint_id=None, done_at=NOW - timedelta(days=40))
    fresh_done = _item(2, ItemState.DONE, sprint_id=None, done_at=NOW - timedelta(days=2))
    open_item = _item(3, sprint_id=None)
    epic = _item(4, sprint_id=None, type=ItemType.EPIC)
    sprint, scope = analytics.select_scope([old_done, fresh_done, open_item, epic], [], NOW)
    assert sprint is None
    assert {i.key for i in scope} == {"T-2", "T-3"}


def test_risk_detection_finds_what_a_scrum_master_would(team) -> None:
    sprint = _sprint(days_in=7)
    scope = [
        _item(1, ItemState.BLOCKED, assignee="Bob", priority=Priority.HIGH),
        _item(2, ItemState.IN_PROGRESS, assignee="Bob"),
        _item(3, ItemState.IN_PROGRESS, assignee="Bob"),
        _item(4, ItemState.IN_PROGRESS, assignee="Bob"),
        _item(5, ItemState.IN_PROGRESS, assignee="Alice", updated_at=NOW - timedelta(days=5)),
        _item(6, priority=Priority.CRITICAL),  # unassigned, urgent
        _item(7, ItemState.DONE, assignee="Chen"),
    ]
    report = analytics.build_report(scope, [sprint], team, NOW)
    kinds = {r.kind for r in report.risks}
    assert {"blocked", "overload", "stale", "unassigned_priority", "behind_schedule"} <= kinds
    overload = next(r for r in report.risks if r.kind == "overload")
    assert "Bob Martin" in overload.detail  # first names resolve to the roster
    assert report.health_score < 60 and report.health_label == "at risk"
    bob = next(m for m in report.workload if m.name == "Bob Martin")
    assert bob.active == 4 and bob.over_limit and bob.blocked == 1


def test_product_owner_is_not_idle_capacity(team) -> None:
    scope = [_item(1, assignee="Alice"), _item(2, assignee="Bob"), _item(3, assignee="Chen"),
             _item(4, assignee="Dana"), _item(5)]
    report = analytics.build_report(scope, [_sprint(days_in=1)], team, NOW)
    assert "idle_capacity" not in {r.kind for r in report.risks}
    assert "Priya Shah" not in {m.name for m in report.workload}


def test_healthy_sprint_scores_high(team) -> None:
    sprint = _sprint(days_in=7)
    scope = [_item(i, ItemState.DONE, assignee="Alice", done_at=NOW - timedelta(days=1)) for i in range(1, 4)]
    scope += [_item(4, ItemState.IN_PROGRESS, assignee="Bob"), _item(5, assignee="Chen"), _item(6, assignee="Dana")]
    report = analytics.build_report(scope, [sprint], team, NOW)
    assert report.health_score >= 80, report.risks
    assert report.health_label == "healthy"


def test_health_score_penalties() -> None:
    from scrumbot.core.analytics import Risk

    risks = [Risk(kind="a", severity=Severity.HIGH, title="x", detail=""), Risk(kind="b", severity=Severity.LOW, title="y", detail="")]
    assert analytics.health_score(risks) == (79, "needs attention")
    assert analytics.health_score([])[0] == 100


def test_risk_fingerprint_is_stable_for_dedupe() -> None:
    from scrumbot.core.analytics import Risk

    a = Risk(kind="blocked", severity=Severity.HIGH, title="1 blocked", detail="", items=["T-1"])
    b = Risk(kind="blocked", severity=Severity.HIGH, title="1 blocked", detail="", items=["T-1"])
    c = Risk(kind="blocked", severity=Severity.HIGH, title="1 blocked", detail="", items=["T-2"])
    assert a.fingerprint == b.fingerprint != c.fingerprint


def test_flow_metrics_and_velocity() -> None:
    done = [
        _item(i, ItemState.DONE, sprint_id="old", started_at=NOW - timedelta(days=4 + i),
              done_at=NOW - timedelta(days=i), created_at=NOW - timedelta(days=10 + i))
        for i in range(1, 4)
    ]
    flow = analytics.flow_metrics(done + [_item(9, ItemState.IN_PROGRESS, started_at=NOW - timedelta(days=6))], NOW)
    assert flow["completed"] == 3
    assert flow["cycle_time_days"]["median"] == 4.0
    assert flow["lead_time_days"]["median"] == 10.0
    assert flow["wip"] == 1 and flow["oldest_in_progress"][0]["age_days"] == 6
    closed = Sprint(id="old", name="Sprint 0", state="closed", end=NOW - timedelta(days=1))
    vel = analytics.velocity(done, [closed])
    assert vel == {"unit": "points", "history": [{"sprint": "Sprint 0", "completed": 9}], "average": 9.0}


def test_readiness_and_plan(team) -> None:
    ready = _item(1, sprint_id=None, description="Acceptance criteria:\n- [ ] works", priority=Priority.HIGH)
    vague = _item(2, sprint_id=None, points=None, description="")
    huge = _item(3, sprint_id=None, points=13, description="Given a user when they pay then it works")
    assert analytics.item_readiness(ready, team, NOW) == []
    issues = analytics.item_readiness(vague, team, NOW)
    assert "not estimated" in issues and "no description" in issues
    assert any("too large" in i for i in analytics.item_readiness(huge, team, NOW))

    readiness = analytics.backlog_readiness([ready, vague, huge], [], team, now=NOW)
    assert readiness["backlog_size"] == 3 and readiness["ready"] == 1

    plan = analytics.suggest_sprint_plan([ready, vague, huge], [], team, capacity_points=10, now=NOW)
    assert [i["key"] for i in plan["selected"]] == ["T-1"]
    assert plan["needs_estimate"] == ["T-2"] and plan["needs_split"] == ["T-3"]
