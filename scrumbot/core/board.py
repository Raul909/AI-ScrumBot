"""Board service: a cached, normalised view over whichever tracker is configured.

Every consumer (agent tools, the briefing, scheduled digests, REST API, MCP)
reads through one :class:`Board`, so a burst of questions costs one tracker
round-trip, team-specific status mappings are applied in one place, and writes
invalidate the cache so the next read is fresh.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from scrumbot.core.analytics import SprintReport, build_report
from scrumbot.core.models import (
    ItemState,
    Sprint,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    utcnow,
)
from scrumbot.team import TeamProfile
from scrumbot.trackers.base import Tracker

logger = logging.getLogger(__name__)


class BoardData(BaseModel):
    items: List[WorkItem] = Field(default_factory=list)
    sprints: List[Sprint] = Field(default_factory=list)
    fetched_at: datetime


class Board:
    """Read-through cache + write proxy for a :class:`Tracker`."""

    def __init__(self, tracker: Tracker, team: TeamProfile, ttl_seconds: float = 60) -> None:
        self.tracker = tracker
        self.team = team
        self._ttl = ttl_seconds
        self._cached: Optional[BoardData] = None
        self._expires = 0.0
        self._lock = asyncio.Lock()

    # --- reads ------------------------------------------------------------------

    async def data(self, refresh: bool = False) -> BoardData:
        async with self._lock:
            if not refresh and self._cached is not None and time.monotonic() < self._expires:
                return self._cached
            items, sprints = await asyncio.gather(
                self.tracker.list_items(), self.tracker.list_sprints()
            )
            self._apply_status_map(items)
            self._cached = BoardData(items=items, sprints=sprints, fetched_at=utcnow())
            self._expires = time.monotonic() + self._ttl
            return self._cached

    def _apply_status_map(self, items: List[WorkItem]) -> None:
        overrides = {k.strip().lower(): v for k, v in self.team.status_map.items()}
        if not overrides:
            return
        for item in items:
            state = overrides.get(item.status.strip().lower())
            if state is not None:
                item.state = ItemState(state)

    def invalidate(self) -> None:
        self._expires = 0.0

    async def report(self, now: Optional[datetime] = None) -> SprintReport:
        data = await self.data()
        return build_report(data.items, data.sprints, self.team, now)

    async def find_item(self, ref: str) -> Optional[WorkItem]:
        """Find an item by key or id (case-insensitive, tolerant of a leading '#')."""
        needle = ref.strip().lstrip("#").lower()
        data = await self.data()
        for item in data.items:
            if needle in (item.id.lower(), (item.key or "").lower().lstrip("#")):
                return item
        try:
            return await self.tracker.get_item(ref.strip())
        except Exception:  # noqa: BLE001 - a miss is not an error
            return None

    # --- writes -----------------------------------------------------------------

    async def create(self, draft: WorkItemDraft) -> WorkItem:
        item = await self.tracker.create_item(draft)
        self.invalidate()
        return item

    async def update(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        item = await self.tracker.update_item(item_id, update)
        self.invalidate()
        return item

    async def comment(self, item_id: str, text: str) -> None:
        await self.tracker.add_comment(item_id, text)
        self.invalidate()
