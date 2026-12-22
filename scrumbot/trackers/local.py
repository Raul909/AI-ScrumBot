"""Built-in board stored in SQLite.

Lets a team use ScrumBot with *no* external tracker at all (great for small
startups and for trying the bot in a minute), and powers ``scrumbot demo``.
It supports the full feature set, including sprint administration.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from scrumbot.core.models import (
    CANONICAL_STATUS,
    ItemState,
    ItemType,
    Priority,
    Sprint,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    normalize_state,
    parse_date,
    parse_dt,
    utcnow,
)
from scrumbot.memory.db import Database
from scrumbot.trackers.base import NotSupported, Tracker

_SCHEMA = """
CREATE TABLE IF NOT EXISTS board_sprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'active',
    start TEXT,
    end TEXT
);
CREATE TABLE IF NOT EXISTS board_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT 'task',
    state TEXT NOT NULL DEFAULT 'todo',
    assignee TEXT,
    priority TEXT NOT NULL DEFAULT 'none',
    points REAL,
    sprint_id INTEGER REFERENCES board_sprints(id),
    parent_id INTEGER,
    labels TEXT NOT NULL DEFAULT '',
    due_date TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS board_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES board_items(id),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_HISTORY_DAYS = 60


class LocalTracker(Tracker):
    name = "local"
    capabilities = frozenset({"write", "comments", "sprints", "sprint_admin"})

    def __init__(self, db: Database, prefix: str = "SB") -> None:
        self.db = db
        self.prefix = prefix.upper()

    async def init(self) -> LocalTracker:
        await self.db.script(_SCHEMA)
        return self

    # --- mapping ----------------------------------------------------------------

    def _key(self, row_id: Any) -> str:
        return f"{self.prefix}-{row_id}"

    def _row_id(self, ref: str) -> int:
        text = ref.strip().upper().lstrip("#")
        if text.startswith(self.prefix + "-"):
            text = text[len(self.prefix) + 1 :]
        try:
            return int(text)
        except ValueError:
            raise NotSupported(f"'{ref}' is not a valid item key (expected {self.prefix}-<number>)") from None

    def _to_item(self, row: Dict[str, Any]) -> WorkItem:
        state = ItemState(row["state"])
        return WorkItem(
            id=str(row["id"]),
            key=self._key(row["id"]),
            title=row["title"],
            description=row["description"],
            type=ItemType(row["type"]),
            status=CANONICAL_STATUS[state],
            state=state,
            assignee=row["assignee"],
            priority=Priority(row["priority"]),
            points=row["points"],
            sprint_id=str(row["sprint_id"]) if row["sprint_id"] is not None else None,
            parent_id=self._key(row["parent_id"]) if row["parent_id"] else None,
            labels=[x for x in row["labels"].split(",") if x],
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
            started_at=parse_dt(row["started_at"]),
            done_at=parse_dt(row["done_at"]),
            due_date=parse_date(row["due_date"]),
        )

    @staticmethod
    def _to_sprint(row: Dict[str, Any]) -> Sprint:
        return Sprint(
            id=str(row["id"]),
            name=row["name"],
            goal=row["goal"],
            state=row["state"],
            start=parse_dt(row["start"]),
            end=parse_dt(row["end"]),
        )

    # --- reads ------------------------------------------------------------------

    async def list_items(self) -> List[WorkItem]:
        cutoff = (utcnow() - timedelta(days=_HISTORY_DAYS)).isoformat()
        rows = await self.db.fetchall(
            "SELECT * FROM board_items WHERE state != 'done' OR done_at >= ? OR sprint_id IN "
            "(SELECT id FROM board_sprints ORDER BY id DESC LIMIT 6) ORDER BY id",
            (cutoff,),
        )
        return [self._to_item(r) for r in rows]

    async def list_sprints(self) -> List[Sprint]:
        rows = await self.db.fetchall("SELECT * FROM board_sprints ORDER BY id DESC LIMIT 10")
        return [self._to_sprint(r) for r in rows]

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        row = await self.db.fetchone("SELECT * FROM board_items WHERE id = ?", (self._row_id(item_id),))
        return self._to_item(row) if row else None

    async def _active_sprint_row(self) -> Optional[Dict[str, Any]]:
        return await self.db.fetchone("SELECT * FROM board_sprints WHERE state = 'active' ORDER BY id DESC")

    # --- writes -----------------------------------------------------------------

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        now = utcnow().isoformat()
        sprint_id = int(draft.sprint_id) if draft.sprint_id else None
        parent = self._row_id(draft.parent_id) if draft.parent_id else None
        row_id = await self.db.execute(
            """INSERT INTO board_items(title, description, type, state, assignee, priority, points,
                   sprint_id, parent_id, labels, created_at, updated_at)
               VALUES (?, ?, ?, 'todo', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                draft.title,
                draft.description,
                draft.type.value,
                draft.assignee,
                (draft.priority or Priority.NONE).value,
                draft.points,
                sprint_id,
                parent,
                ",".join(draft.labels),
                now,
                now,
            ),
        )
        item = await self.get_item(str(row_id))
        assert item is not None
        return item

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        row_id = self._row_id(item_id)
        row = await self.db.fetchone("SELECT * FROM board_items WHERE id = ?", (row_id,))
        if row is None:
            raise NotSupported(f"item {item_id} not found")
        now = utcnow().isoformat()
        fields: Dict[str, Any] = {"updated_at": now}
        if update.title is not None:
            fields["title"] = update.title
        if update.description is not None:
            fields["description"] = update.description
        if update.assignee is not None:
            fields["assignee"] = update.assignee or None
        if update.points is not None:
            fields["points"] = update.points
        if update.priority is not None:
            fields["priority"] = update.priority.value
        if update.sprint_id is not None:
            fields["sprint_id"] = int(update.sprint_id) if update.sprint_id else None
        if update.status is not None:
            state = normalize_state(update.status)
            fields["state"] = state.value
            if state.is_active and not row["started_at"]:
                fields["started_at"] = now
            if state is ItemState.DONE:
                fields["done_at"] = row["done_at"] or now
                fields["started_at"] = row["started_at"] or now
            else:
                fields["done_at"] = None
        assignments = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(
            f"UPDATE board_items SET {assignments} WHERE id = ?", (*fields.values(), row_id)
        )
        item = await self.get_item(str(row_id))
        assert item is not None
        return item

    async def add_comment(self, item_id: str, text: str) -> None:
        row_id = self._row_id(item_id)
        await self.db.execute(
            "INSERT INTO board_comments(item_id, body, created_at) VALUES (?, ?, ?)",
            (row_id, text, utcnow().isoformat()),
        )
        await self.db.execute(
            "UPDATE board_items SET updated_at = ? WHERE id = ?", (utcnow().isoformat(), row_id)
        )

    async def start_sprint(
        self, name: str, goal: str, length_days: int, item_ids: List[str]
    ) -> Sprint:
        if await self._active_sprint_row() is not None:
            raise NotSupported("a sprint is already active - close it first")
        start = utcnow()
        sprint_id = await self.db.execute(
            "INSERT INTO board_sprints(name, goal, state, start, end) VALUES (?, ?, 'active', ?, ?)",
            (name, goal, start.isoformat(), (start + timedelta(days=length_days)).isoformat()),
        )
        for ref in item_ids:
            await self.db.execute(
                "UPDATE board_items SET sprint_id = ? WHERE id = ?", (sprint_id, self._row_id(ref))
            )
        row = await self.db.fetchone("SELECT * FROM board_sprints WHERE id = ?", (sprint_id,))
        return self._to_sprint(row or {})

    async def close_sprint(self) -> Sprint:
        row = await self._active_sprint_row()
        if row is None:
            raise NotSupported("there is no active sprint")
        await self.db.execute("UPDATE board_sprints SET state = 'closed' WHERE id = ?", (row["id"],))
        # Unfinished work goes back to the backlog, as in Scrum.
        await self.db.execute(
            "UPDATE board_items SET sprint_id = NULL WHERE sprint_id = ? AND state != 'done'",
            (row["id"],),
        )
        row["state"] = "closed"
        return self._to_sprint(row)

    # --- demo data --------------------------------------------------------------

    async def is_empty(self) -> bool:
        row = await self.db.fetchone("SELECT COUNT(*) AS n FROM board_items")
        return not row or row["n"] == 0

    async def seed_demo(self, now: Optional[datetime] = None) -> None:
        """Populate a realistic mid-sprint board with history and a few problems."""
        now = now or utcnow()

        def ago(days: float) -> str:
            return (now - timedelta(days=days)).isoformat()

        async def sprint(name: str, goal: str, state: str, start: float, end: float) -> int:
            return await self.db.execute(
                "INSERT INTO board_sprints(name, goal, state, start, end) VALUES (?, ?, ?, ?, ?)",
                (name, goal, state, ago(start), ago(end)),
            )

        s5 = await sprint("Sprint 5", "Self-serve onboarding", "closed", 34, 20)
        s6 = await sprint("Sprint 6", "Invoices in the dashboard", "closed", 20, 6)
        s7 = await sprint("Sprint 7", "Customers can pay with a saved card", "active", 6, -8)

        ac = "\n\nAcceptance criteria:\n- [ ] Given a signed-in user, when they ..., then ..."
        rows = [
            # (title, type, state, assignee, priority, points, sprint, created, updated, started, done, desc)
            ("Onboarding checklist UI", "story", "done", "Alice", "high", 5, s5, 40, 22, 30, 22, ac),
            ("Email verification flow", "story", "done", "Bob", "high", 8, s5, 40, 21, 29, 21, ac),
            ("Seed sample workspace", "task", "done", "Chen", "medium", 3, s5, 38, 24, 27, 24, ""),
            ("Invoice list endpoint", "story", "done", "Bob", "high", 5, s6, 25, 9, 18, 9, ac),
            ("Invoice PDF download", "story", "done", "Alice", "medium", 8, s6, 25, 8, 16, 8, ac),
            ("Fix currency rounding in totals", "bug", "done", "Dana", "high", 3, s6, 22, 12, 14, 12, ""),
            ("Dashboard invoice filters", "story", "done", "Chen", "low", 5, s6, 24, 7, 13, 7, ac),
            ("Saved-card data model and migration", "task", "done", "Alice", "high", 5, s7, 8, 3, 5, 3, ""),
            ("Card vault integration (PSP tokens)", "story", "in_progress", "Bob", "critical", 8, s7, 8, 0.5, 5, None, ac),
            ("Saved cards list in checkout", "story", "in_progress", "Alice", "high", 5, s7, 8, 4.6, 4, None, ac),
            ("3-D Secure challenge handling", "story", "blocked", "Bob", "high", 5, s7, 8, 2.5, 3, None, ac + "\nBlocked: waiting for PSP sandbox credentials."),
            ("Delete a saved card", "story", "in_review", "Chen", "medium", 3, s7, 8, 1, 3, None, ac),
            ("Audit log for card events", "task", "in_progress", "Bob", "medium", 3, s7, 7, 1, 2, None, ""),
            ("Retry failed card payments", "story", "in_progress", "Bob", "medium", 5, s7, 5, 1.2, 1, None, ""),
            ("PCI scope review with security", "task", "todo", None, "high", 2, s7, 3, 3, None, None, ""),
            ("Card expiry reminder emails", "story", "todo", "Dana", "low", 3, s7, 8, 6, None, None, ac),
            ("Checkout copy updates", "task", "done", "Dana", "low", 1, s7, 8, 0.4, 2, 0.4, ""),
            ("Payment method analytics", "story", "done", "Chen", "medium", 3, s7, 8, 2, 5, 2, ac),
            # backlog
            ("Apple Pay support", "story", "todo", None, "high", 8, None, 15, 15, None, None, ac),
            ("Refunds", "story", "todo", None, "high", 13, None, 30, 30, None, None, "Customers can refund."),
            ("Multi-currency wallets", "feature", "todo", None, "medium", None, None, 45, 45, None, None, ""),
            ("Improve checkout page load time", "task", "todo", None, "medium", 3, None, 12, 12, None, None, "LCP under 2s on 4G."),
            ("Dark mode", "story", "todo", None, "low", None, None, 120, 120, None, None, ""),
        ]
        await self.db.executemany(
            """INSERT INTO board_items(title, type, state, assignee, priority, points, sprint_id,
                   created_at, updated_at, started_at, done_at, description)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    title,
                    typ,
                    state,
                    assignee,
                    prio,
                    pts,
                    sprint_id,
                    ago(created),
                    ago(updated),
                    ago(started) if started is not None else None,
                    ago(done) if done is not None else None,
                    desc.strip(),
                )
                for (title, typ, state, assignee, prio, pts, sprint_id, created, updated, started, done, desc) in rows
            ],
        )
