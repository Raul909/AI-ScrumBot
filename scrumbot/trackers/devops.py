"""Adapter for the original custom DevOps board API.

Endpoints (unchanged from ScrumBot v3, so existing deployments keep working):

* ``GET  /bot/resources``                -> ``{epics, features, stories, tasks, sprints?}``
* ``PUT  /devops/nodes/{type}/{id}``     -> update a node
* ``POST /bot/tasks``                    -> create a task (optionally under ``storyId``)

Field names are probed defensively because custom backends vary.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from scrumbot.core.models import (
    ItemType,
    Sprint,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    normalize_priority,
    normalize_state,
    parse_date,
    parse_dt,
)
from scrumbot.http import HttpApi
from scrumbot.trackers.base import NotSupported, Tracker

_COLLECTIONS = {
    ItemType.EPIC: ("epics",),
    ItemType.FEATURE: ("features",),
    ItemType.STORY: ("stories", "userStories", "user_stories"),
    ItemType.TASK: ("tasks",),
}


def _first(node: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = node.get(key)
        if value not in (None, ""):
            return value
    return None


def _name(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        return _first(value, "name", "displayName", "username", "email")
    return str(value) if value not in (None, "") else None


class DevOpsTracker(Tracker):
    name = "devops"
    capabilities = frozenset({"write"})

    def __init__(self, api: HttpApi) -> None:
        self.api = api
        self._types: Dict[str, ItemType] = {}

    async def aclose(self) -> None:
        await self.api.aclose()

    async def _resources(self) -> Dict[str, Any]:
        data = await self.api.get("/bot/resources")
        return data if isinstance(data, dict) else {}

    def _to_item(self, node: Dict[str, Any], item_type: ItemType) -> WorkItem:
        item_id = str(_first(node, "id", "_id", "key"))
        status = str(_first(node, "status", "state") or "To Do")
        sprint = _first(node, "sprintId", "sprint_id", "sprint")
        if isinstance(sprint, dict):
            sprint = _first(sprint, "id", "_id")
        return WorkItem(
            id=item_id,
            key=_first(node, "key", "code"),
            title=str(_first(node, "title", "name", "subject") or item_id),
            description=str(_first(node, "description", "body") or ""),
            type=item_type,
            status=status,
            state=normalize_state(status),
            assignee=_name(_first(node, "assignee", "assignedTo", "owner")),
            priority=normalize_priority(_first(node, "priority")),
            points=_first(node, "points", "storyPoints", "estimate"),
            sprint_id=str(sprint) if sprint is not None else None,
            parent_id=_first(node, "storyId", "featureId", "epicId", "parentId"),
            created_at=parse_dt(_first(node, "createdAt", "created_at")),
            updated_at=parse_dt(_first(node, "updatedAt", "updated_at")),
            started_at=parse_dt(_first(node, "startedAt", "started_at")),
            done_at=parse_dt(_first(node, "completedAt", "doneAt", "done_at", "closedAt")),
            due_date=parse_date(_first(node, "dueDate", "due_date", "due")),
            url=_first(node, "url", "link"),
        )

    async def list_items(self) -> List[WorkItem]:
        data = await self._resources()
        items: List[WorkItem] = []
        for item_type, keys in _COLLECTIONS.items():
            for key in keys:
                for node in data.get(key) or []:
                    if isinstance(node, dict):
                        item = self._to_item(node, item_type)
                        self._types[item.id] = item_type
                        items.append(item)
        return items

    async def list_sprints(self) -> List[Sprint]:
        data = await self._resources()
        sprints = []
        for node in data.get("sprints") or []:
            state = str(_first(node, "state", "status") or "active").lower()
            sprints.append(
                Sprint(
                    id=str(_first(node, "id", "_id")),
                    name=str(_first(node, "name", "title") or "Sprint"),
                    goal=str(_first(node, "goal") or ""),
                    state="closed" if state in ("closed", "completed", "done") else ("future" if state in ("future", "planned") else "active"),
                    start=parse_dt(_first(node, "startDate", "start")),
                    end=parse_dt(_first(node, "endDate", "end")),
                )
            )
        return sprints

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        if item_id not in self._types:
            await self.list_items()
        item_type = self._types.get(item_id)
        if item_type is None:
            raise NotSupported(f"item {item_id} not found on the DevOps board")
        fields = {
            k: v
            for k, v in {
                "title": update.title,
                "description": update.description,
                "status": update.status,
                "assignee": update.assignee,
                "points": update.points,
                "priority": update.priority.value if update.priority else None,
                "sprintId": update.sprint_id,
            }.items()
            if v is not None
        }
        result = await self.api.put(f"/devops/nodes/{item_type.value}/{item_id}", json=fields)
        node = result.get("data", result) if isinstance(result, dict) else None
        if isinstance(node, dict) and _first(node, "id", "_id"):
            return self._to_item(node, item_type)
        refreshed = await self.get_item(item_id)
        if refreshed is None:
            raise NotSupported(f"item {item_id} disappeared after update")
        return refreshed

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        payload: Dict[str, Any] = {"title": draft.title, "description": draft.description}
        if draft.parent_id:
            payload["storyId"] = draft.parent_id
        if draft.assignee:
            payload["assignee"] = draft.assignee
        if draft.points is not None:
            payload["points"] = draft.points
        result = await self.api.post("/bot/tasks", json=payload)
        node = result.get("data", result) if isinstance(result, dict) else {}
        if not isinstance(node, dict) or not _first(node, "id", "_id"):
            node = {"id": "new", **payload}
        return self._to_item(node, ItemType.TASK)
