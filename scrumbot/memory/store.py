"""Team memory: what a good Scrum Master remembers between conversations.

* **Standup updates** -- per person per day, from any platform.
* **Decisions** -- what was decided, why, and by whom.
* **Action items** -- owners and due dates, so retro actions actually get done.
* **Insight log** -- which risks/messages were already raised, so proactive
  messages never nag about the same thing twice in a day (survives restarts).
* **LLM usage** -- tokens per day and purpose, for budgets and cost reporting.
* **Ceremony runs** -- which scheduled jobs already ran today, so a restart
  neither replays nor loses one.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from scrumbot.core.models import utcnow
from scrumbot.memory.db import Database

_SCHEMA = """
CREATE TABLE IF NOT EXISTS standups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    person TEXT NOT NULL,
    yesterday TEXT NOT NULL DEFAULT '',
    today TEXT NOT NULL DEFAULT '',
    blockers TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(day, person)
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    made_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS action_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    due TEXT,
    source TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE TABLE IF NOT EXISTS insight_log (
    fingerprint TEXT PRIMARY KEY,
    reported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_usage (
    day TEXT NOT NULL,
    purpose TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, purpose)
);
CREATE TABLE IF NOT EXISTS ceremony_runs (
    job TEXT NOT NULL,
    day TEXT NOT NULL,
    ran_at TEXT NOT NULL,
    PRIMARY KEY (job, day)
);
"""

_EMPTY_BLOCKERS = {"", "none", "no", "nope", "n/a", "na", "-", "nothing", "no blockers"}


def has_blocker(text: Optional[str]) -> bool:
    return (text or "").strip().lower().rstrip(".") not in _EMPTY_BLOCKERS


class TeamMemory:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def init(self) -> TeamMemory:
        await self.db.script(_SCHEMA)
        return self

    # --- standups -------------------------------------------------------------

    async def record_standup(
        self,
        person: str,
        yesterday: str = "",
        today: str = "",
        blockers: str = "",
        day: Optional[date] = None,
        source: str = "",
    ) -> Dict[str, Any]:
        """Insert or replace ``person``'s update for ``day`` (default: today)."""
        day_str = (day or utcnow().date()).isoformat()
        await self.db.execute(
            """INSERT INTO standups(day, person, yesterday, today, blockers, source, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(day, person) DO UPDATE SET
                 yesterday=excluded.yesterday, today=excluded.today,
                 blockers=excluded.blockers, source=excluded.source,
                 created_at=excluded.created_at""",
            (day_str, person, yesterday, today, blockers, source, utcnow().isoformat()),
        )
        return {"day": day_str, "person": person, "yesterday": yesterday, "today": today, "blockers": blockers}

    async def standups(self, day: Optional[date] = None) -> List[Dict[str, Any]]:
        day_str = (day or utcnow().date()).isoformat()
        return await self.db.fetchall(
            "SELECT person, yesterday, today, blockers, source, created_at FROM standups "
            "WHERE day = ? ORDER BY created_at",
            (day_str,),
        )

    async def recent_blockers(self, days: int = 3) -> List[Dict[str, Any]]:
        since = (utcnow().date() - timedelta(days=days)).isoformat()
        rows = await self.db.fetchall(
            "SELECT day, person, blockers FROM standups WHERE day >= ? ORDER BY day DESC",
            (since,),
        )
        return [r for r in rows if has_blocker(r["blockers"])]

    # --- decisions ------------------------------------------------------------

    async def log_decision(self, title: str, detail: str = "", made_by: str = "") -> Dict[str, Any]:
        row_id = await self.db.execute(
            "INSERT INTO decisions(title, detail, made_by, created_at) VALUES (?, ?, ?, ?)",
            (title, detail, made_by, utcnow().isoformat()),
        )
        return {"id": row_id, "title": title, "detail": detail, "made_by": made_by}

    async def decisions(self, query: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        if query.strip():
            like = f"%{query.strip()}%"
            return await self.db.fetchall(
                "SELECT * FROM decisions WHERE title LIKE ? OR detail LIKE ? "
                "ORDER BY id DESC LIMIT ?",
                (like, like, limit),
            )
        return await self.db.fetchall("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,))

    # --- action items ---------------------------------------------------------

    async def add_action_item(
        self, description: str, owner: str = "", due: Optional[str] = None, source: str = ""
    ) -> Dict[str, Any]:
        row_id = await self.db.execute(
            "INSERT INTO action_items(description, owner, due, source, created_at) VALUES (?, ?, ?, ?, ?)",
            (description, owner, due or None, source, utcnow().isoformat()),
        )
        return {"id": row_id, "description": description, "owner": owner, "due": due, "status": "open"}

    async def action_items(self, status: str = "open", owner: str = "") -> List[Dict[str, Any]]:
        sql = "SELECT * FROM action_items WHERE 1=1"
        params: List[Any] = []
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if owner:
            sql += " AND lower(owner) = lower(?)"
            params.append(owner)
        rows = await self.db.fetchall(sql + " ORDER BY id DESC LIMIT 50", params)
        today = utcnow().date().isoformat()
        for row in rows:
            row["overdue"] = bool(row["status"] == "open" and row["due"] and row["due"] < today)
        return rows

    async def close_action_item(self, item_id: int) -> bool:
        row = await self.db.fetchone("SELECT id FROM action_items WHERE id = ? AND status = 'open'", (item_id,))
        if row is None:
            return False
        await self.db.execute(
            "UPDATE action_items SET status = 'done', closed_at = ? WHERE id = ?",
            (utcnow().isoformat(), item_id),
        )
        return True

    # --- insight dedup --------------------------------------------------------

    async def filter_unreported(self, fingerprints: List[str], within_hours: int = 20) -> List[str]:
        """Return the fingerprints not reported within the last ``within_hours``."""
        if not fingerprints:
            return []
        cutoff = (utcnow() - timedelta(hours=within_hours)).isoformat()
        marks = ",".join("?" for _ in fingerprints)
        rows = await self.db.fetchall(
            f"SELECT fingerprint FROM insight_log WHERE reported_at >= ? AND fingerprint IN ({marks})",
            [cutoff, *fingerprints],
        )
        seen = {r["fingerprint"] for r in rows}
        return [f for f in fingerprints if f not in seen]

    async def mark_reported(self, fingerprints: List[str], at: Optional[datetime] = None) -> None:
        stamp = (at or utcnow()).isoformat()
        await self.db.executemany(
            "INSERT INTO insight_log(fingerprint, reported_at) VALUES (?, ?) "
            "ON CONFLICT(fingerprint) DO UPDATE SET reported_at = excluded.reported_at",
            [(f, stamp) for f in fingerprints],
        )

    # --- usage metering -------------------------------------------------------

    async def record_usage(self, purpose: str, input_tokens: int, output_tokens: int) -> None:
        await self.db.execute(
            """INSERT INTO llm_usage(day, purpose, calls, input_tokens, output_tokens)
               VALUES (?, ?, 1, ?, ?)
               ON CONFLICT(day, purpose) DO UPDATE SET
                 calls = calls + 1,
                 input_tokens = input_tokens + excluded.input_tokens,
                 output_tokens = output_tokens + excluded.output_tokens""",
            (utcnow().date().isoformat(), purpose, int(input_tokens or 0), int(output_tokens or 0)),
        )

    async def tokens_today(self) -> int:
        row = await self.db.fetchone(
            "SELECT COALESCE(SUM(input_tokens + output_tokens), 0) AS n FROM llm_usage WHERE day = ?",
            (utcnow().date().isoformat(),),
        )
        return int(row["n"]) if row else 0

    async def usage(self, days: int = 7) -> List[Dict[str, Any]]:
        since = (utcnow().date() - timedelta(days=days - 1)).isoformat()
        return await self.db.fetchall(
            "SELECT day, purpose, calls, input_tokens, output_tokens FROM llm_usage "
            "WHERE day >= ? ORDER BY day DESC, purpose",
            (since,),
        )

    # --- ceremony runs --------------------------------------------------------

    async def has_run(self, job: str, day: date) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 AS ok FROM ceremony_runs WHERE job = ? AND day = ?", (job, day.isoformat())
        )
        return row is not None

    async def mark_run(self, job: str, day: date) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO ceremony_runs(job, day, ran_at) VALUES (?, ?, ?)",
            (job, day.isoformat(), utcnow().isoformat()),
        )
