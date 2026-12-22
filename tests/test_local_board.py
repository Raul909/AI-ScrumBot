"""Built-in board, board cache and team memory (all on a real temp SQLite file)."""
from __future__ import annotations

from datetime import date, timedelta

from scrumbot.core.board import Board
from scrumbot.core.models import ItemState, WorkItemDraft, WorkItemUpdate
from scrumbot.memory.db import Database
from scrumbot.memory.store import TeamMemory, has_blocker
from scrumbot.trackers.local import LocalTracker


async def test_local_tracker_lifecycle(tmp_path) -> None:
    db = Database(str(tmp_path / "board.db"))
    tracker = await LocalTracker(db, prefix="SB").init()
    try:
        assert await tracker.is_empty()
        item = await tracker.create_item(WorkItemDraft(title="Add login page", points=3, assignee="Alice"))
        assert item.key == "SB-1" and item.state is ItemState.TODO

        moved = await tracker.update_item("SB-1", WorkItemUpdate(status="in progress"))
        assert moved.state is ItemState.IN_PROGRESS and moved.started_at is not None
        done = await tracker.update_item(moved.id, WorkItemUpdate(status="Done"))
        assert done.state is ItemState.DONE and done.done_at is not None

        await tracker.add_comment("SB-1", "Shipped behind a flag")
        sprint = await tracker.start_sprint("Sprint 1", "Login works", 14, [])
        assert sprint.state == "active"
        leftover = await tracker.create_item(WorkItemDraft(title="Password reset flow", sprint_id=sprint.id))
        closed = await tracker.close_sprint()
        assert closed.state == "closed"
        assert (await tracker.get_item(leftover.id)).sprint_id is None  # back to the backlog
    finally:
        await db.close()


async def test_demo_board_tells_a_story(tmp_path, team) -> None:
    db = Database(str(tmp_path / "demo.db"))
    tracker = await LocalTracker(db).init()
    try:
        await tracker.seed_demo()
        board = Board(tracker, team, ttl_seconds=60)
        report = await board.report()
        assert report.snapshot.sprint and report.snapshot.sprint.goal
        kinds = {r.kind for r in report.risks}
        # The demo exists to show the brain at work: it must surface real problems.
        assert {"blocked", "overload", "stale", "unassigned_priority"} <= kinds
        assert (await board.find_item("sb-11")) is not None  # case-insensitive key lookup
        data = await board.data()
        assert len([s for s in data.sprints if s.state == "closed"]) == 2
    finally:
        await db.close()


async def test_board_cache_invalidates_on_write(tmp_path, team) -> None:
    db = Database(str(tmp_path / "cache.db"))
    tracker = await LocalTracker(db).init()
    try:
        board = Board(tracker, team, ttl_seconds=3600)
        assert (await board.data()).items == []
        await board.create(WorkItemDraft(title="Write the onboarding guide"))
        assert len((await board.data()).items) == 1
    finally:
        await db.close()


async def test_team_memory(tmp_path) -> None:
    db = Database(str(tmp_path / "memory.db"))
    memory = await TeamMemory(db).init()
    try:
        today = date(2026, 3, 11)
        await memory.record_standup("Alice Kim", "API", "UI", "none", day=today, source="slack")
        await memory.record_standup("Alice Kim", "API", "UI tests", "waiting on design", day=today, source="slack")
        updates = await memory.standups(today)
        assert len(updates) == 1 and updates[0]["today"] == "UI tests"  # upsert, not duplicate

        decision = await memory.log_decision("Adopt trunk-based development", "Short-lived branches", "team")
        assert decision["id"]
        assert (await memory.decisions("trunk"))[0]["title"].startswith("Adopt")

        overdue = await memory.add_action_item("Fix flaky CI", "Bob", (today - timedelta(days=30)).isoformat())
        items = await memory.action_items("open")
        assert items[0]["overdue"] is True
        assert await memory.close_action_item(overdue["id"])
        assert await memory.action_items("open") == []

        fresh = await memory.filter_unreported(["blocked:SB-1", "stale:SB-2"])
        await memory.mark_reported(fresh)
        assert await memory.filter_unreported(["blocked:SB-1", "overload:Bob"]) == ["overload:Bob"]

        await memory.record_usage("agent", 1200, 300)
        assert await memory.tokens_today() == 1500
        assert not await memory.has_run("standup_prompt", today)
        await memory.mark_run("standup_prompt", today)
        assert await memory.has_run("standup_prompt", today)
    finally:
        await db.close()


def test_has_blocker() -> None:
    assert not has_blocker("none")
    assert not has_blocker(" No blockers ")
    assert has_blocker("waiting on legal review")
