"""Tiny async wrapper over stdlib SQLite.

ScrumBot's own state (team memory, the built-in board) needs durable storage
but not a database server. One connection is shared and every statement runs in
a worker thread under a lock, so the event loop never blocks and writes are
serialised.
"""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any, Iterable, List, Optional, Sequence


class Database:
    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._lock = asyncio.Lock()

    async def _run(self, fn, *args: Any) -> Any:
        async with self._lock:
            return await asyncio.to_thread(fn, *args)

    async def script(self, sql: str) -> None:
        await self._run(self._conn.executescript, sql)

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a statement; returns ``lastrowid``."""

        def run() -> int:
            return self._conn.execute(sql, tuple(params)).lastrowid or 0

        return await self._run(run)

    async def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        await self._run(lambda: self._conn.executemany(sql, list(rows)))

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> List[dict]:
        def run() -> List[dict]:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

        return await self._run(run)

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[dict]:
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def close(self) -> None:
        await self._run(self._conn.close)
