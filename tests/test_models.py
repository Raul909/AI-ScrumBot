"""Neutral domain model: status normalisation is what makes every tracker look alike."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from scrumbot.core.models import (
    ItemState,
    ItemType,
    Priority,
    WorkItem,
    WorkItemUpdate,
    days_since,
    normalize_priority,
    normalize_state,
    normalize_type,
    parse_dt,
)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("To Do", ItemState.TODO),
        ("Backlog", ItemState.TODO),
        ("Selected for Development", ItemState.TODO),
        ("In Progress", ItemState.IN_PROGRESS),
        ("Doing", ItemState.IN_PROGRESS),
        ("Code Review", ItemState.IN_REVIEW),
        ("QA", ItemState.IN_REVIEW),
        ("Blocked", ItemState.BLOCKED),
        ("On Hold", ItemState.BLOCKED),
        ("Done", ItemState.DONE),
        ("Closed", ItemState.DONE),
        ("Resolved", ItemState.DONE),
        ("finished", ItemState.DONE),
        ("Fixed", ItemState.DONE),
        ("Won't Do", ItemState.DONE),
        ("Waiting for customer", ItemState.BLOCKED),
        (None, ItemState.TODO),
    ],
)
def test_normalize_state(status, expected) -> None:
    assert normalize_state(status) is expected


def test_status_map_overrides_win() -> None:
    assert normalize_state("Ready for QA", {"Ready for QA": "blocked"}) is ItemState.BLOCKED


def test_priority_and_type_normalisation() -> None:
    assert normalize_priority("P0") is Priority.CRITICAL
    assert normalize_priority("Highest") in (Priority.CRITICAL, Priority.HIGH)
    assert normalize_priority(None) is Priority.NONE
    assert normalize_type("User Story") is ItemType.STORY
    assert normalize_type("Defect") is ItemType.BUG


def test_parse_dt_handles_tracker_formats() -> None:
    assert parse_dt("2026-03-01T10:00:00Z") == datetime(2026, 3, 1, 10, tzinfo=timezone.utc)
    assert parse_dt("2026-03-01T10:00:00.000+0000") == datetime(2026, 3, 1, 10, tzinfo=timezone.utc)
    assert parse_dt("not a date") is None
    assert parse_dt(None) is None


def test_work_item_brief_is_compact() -> None:
    now = datetime(2026, 3, 11, tzinfo=timezone.utc)
    item = WorkItem(
        id="1", key="PROJ-1", title="Login", state=ItemState.IN_PROGRESS, status="In Progress",
        points=3, updated_at=datetime(2026, 3, 8, tzinfo=timezone.utc),
    )
    brief = item.brief(now)
    assert brief["key"] == "PROJ-1"
    assert brief["assignee"] == "unassigned"
    assert brief["days_since_update"] == 3
    assert "priority" not in brief  # empty fields are omitted
    assert days_since(None, now) is None


def test_update_is_empty() -> None:
    assert WorkItemUpdate().is_empty()
    assert not WorkItemUpdate(status="done").is_empty()
