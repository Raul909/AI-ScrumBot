"""The tracker port: what ScrumBot needs from any work-management tool.

Implement :class:`Tracker` (usually ~150 lines over :class:`~scrumbot.http.HttpApi`)
to plug in a new tool. Only ``list_items`` is mandatory; everything else has a
sensible default or raises :class:`NotSupported`, which the brain turns into a
plain explanation for the user.

Contract for ``list_items``: return everything that is *relevant to the team
now* -- all open items plus recently finished ones (enough history for flow
metrics and velocity) -- not the tool's entire archive.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import FrozenSet, List, Optional

from scrumbot.core.models import Sprint, WorkItem, WorkItemDraft, WorkItemUpdate
from scrumbot.http import IntegrationError


class NotSupported(IntegrationError):
    """The configured tracker cannot perform this operation."""


class Tracker(ABC):
    name: str = "tracker"
    #: optional features: "write", "comments", "sprints", "sprint_admin"
    capabilities: FrozenSet[str] = frozenset({"write", "comments"})

    @abstractmethod
    async def list_items(self) -> List[WorkItem]:
        """Open items plus recently completed ones."""

    async def list_sprints(self) -> List[Sprint]:
        """Active, upcoming and recently closed sprints (empty if unsupported)."""
        return []

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        needle = item_id.strip().lower()
        for item in await self.list_items():
            if needle in (item.id.lower(), (item.key or "").lower()):
                return item
        return None

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        raise NotSupported(f"{self.name} does not support creating items")

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        raise NotSupported(f"{self.name} does not support updating items")

    async def add_comment(self, item_id: str, text: str) -> None:
        raise NotSupported(f"{self.name} does not support comments")

    # Sprint administration (used by the built-in local board).
    async def start_sprint(
        self, name: str, goal: str, length_days: int, item_ids: List[str]
    ) -> Sprint:
        raise NotSupported(f"{self.name}: manage sprints in the tool itself")

    async def close_sprint(self) -> Sprint:
        raise NotSupported(f"{self.name}: manage sprints in the tool itself")

    async def check(self) -> str:
        """Connectivity check for ``scrumbot doctor``; returns a short summary."""
        items = await self.list_items()
        sprints = await self.list_sprints()
        return f"{len(items)} items, {len(sprints)} sprints"

    async def aclose(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Release network resources."""
