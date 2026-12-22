"""Azure DevOps Boards adapter.

Auth: a Personal Access Token (``AZURE_DEVOPS_PAT``, Work Items read & write).
Scope: ``AZURE_DEVOPS_WIQL`` if set, otherwise every non-removed work item in the
project that is open or closed in the last 45 days. Team iterations are sprints.

Works with every process template (Basic, Agile, Scrum, CMMI): states are mapped
through their *state category*, so "Committed", "Active" and "Doing" all count
as in progress.
"""
from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from scrumbot.core.models import (
    ItemState,
    ItemType,
    Priority,
    Sprint,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    normalize_state,
    normalize_type,
    parse_date,
    parse_dt,
)
from scrumbot.http import HttpApi
from scrumbot.trackers.base import NotSupported, Tracker

_API = "api-version=7.1"
_STATE_NAMES = {
    "new": ItemState.TODO,
    "proposed": ItemState.TODO,
    "approved": ItemState.TODO,
    "to do": ItemState.TODO,
    "committed": ItemState.IN_PROGRESS,
    "active": ItemState.IN_PROGRESS,
    "doing": ItemState.IN_PROGRESS,
    "in progress": ItemState.IN_PROGRESS,
    "resolved": ItemState.IN_REVIEW,
    "closed": ItemState.DONE,
    "done": ItemState.DONE,
    "removed": ItemState.DONE,
}
_CATEGORY_FOR = {
    ItemState.TODO: ("Proposed",),
    ItemState.IN_PROGRESS: ("InProgress",),
    ItemState.IN_REVIEW: ("Resolved", "InProgress"),
    ItemState.DONE: ("Completed",),
}
_PRIORITY_FROM = {1: Priority.CRITICAL, 2: Priority.HIGH, 3: Priority.MEDIUM, 4: Priority.LOW}
_PRIORITY_TO = {v: k for k, v in _PRIORITY_FROM.items()}
_TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(value: Optional[str]) -> str:
    if not value:
        return ""
    text = re.sub(r"<(br|/p|/div|/li)\s*/?>", "\n", value, flags=re.I)
    return html.unescape(_TAG_RE.sub("", text)).strip()


class AzureBoardsTracker(Tracker):
    name = "azure"
    capabilities = frozenset({"write", "comments", "sprints"})

    def __init__(
        self,
        api: HttpApi,
        *,
        org_url: str,
        project: str,
        team: Optional[str] = None,
        wiql: Optional[str] = None,
        points_field: str = "Microsoft.VSTS.Scheduling.StoryPoints",
        story_type: str = "User Story",
        max_items: int = 500,
    ) -> None:
        self.api = api
        self.org_url = org_url.rstrip("/")
        self.project = project
        self.team = team or f"{project} Team"
        self.points_field = points_field
        self.story_type = story_type
        self.max_items = max_items
        self.wiql = wiql or (
            "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
            "AND [System.State] <> 'Removed' AND ([Microsoft.VSTS.Common.ClosedDate] = '' "
            "OR [Microsoft.VSTS.Common.ClosedDate] >= @Today - 45) ORDER BY [System.ChangedDate] DESC"
        )
        self._p = quote(project)
        self._t = quote(self.team)

    async def aclose(self) -> None:
        await self.api.aclose()

    def _to_item(self, wi: Dict[str, Any]) -> WorkItem:
        f = wi.get("fields", {})
        status = f.get("System.State", "New")
        state = _STATE_NAMES.get(status.lower(), normalize_state(status))
        tags = [t.strip() for t in (f.get("System.Tags") or "").split(";") if t.strip()]
        blocked = str(f.get("Microsoft.VSTS.CMMI.Blocked", "")).lower() == "yes"
        if (blocked or any(t.lower() == "blocked" for t in tags)) and state is not ItemState.DONE:
            state = ItemState.BLOCKED
        assigned = f.get("System.AssignedTo")
        assignee = assigned.get("displayName") if isinstance(assigned, dict) else assigned
        points = f.get(self.points_field)
        if points is None:
            points = f.get("Microsoft.VSTS.Scheduling.Effort") or f.get("Microsoft.VSTS.Scheduling.Size")
        wi_type = f.get("System.WorkItemType", "Task")
        item_type = ItemType.STORY if wi_type in ("User Story", "Product Backlog Item", "Requirement", "Issue") else normalize_type(wi_type)
        wid = str(wi.get("id"))
        return WorkItem(
            id=wid,
            key=wid,
            title=f.get("System.Title", ""),
            description=html_to_text(f.get("System.Description")),
            type=item_type,
            status=status,
            state=state,
            assignee=assignee,
            priority=_PRIORITY_FROM.get(f.get("Microsoft.VSTS.Common.Priority") or 0, Priority.NONE),
            points=points,
            sprint_id=f.get("System.IterationPath"),
            parent_id=str(f["System.Parent"]) if f.get("System.Parent") else None,
            labels=tags,
            created_at=parse_dt(f.get("System.CreatedDate")),
            updated_at=parse_dt(f.get("System.ChangedDate")),
            started_at=parse_dt(f.get("Microsoft.VSTS.Common.ActivatedDate")),
            done_at=parse_dt(f.get("Microsoft.VSTS.Common.ClosedDate")),
            due_date=parse_date(f.get("Microsoft.VSTS.Scheduling.DueDate") or f.get("Microsoft.VSTS.Scheduling.TargetDate")),
            url=f"{self.org_url}/{self._p}/_workitems/edit/{wid}",
        )

    async def list_items(self) -> List[WorkItem]:
        result = await self.api.post(
            f"/{self._p}/{self._t}/_apis/wit/wiql?{_API}&$top={self.max_items}",
            json={"query": self.wiql},
        ) or {}
        ids = [str(w["id"]) for w in result.get("workItems", [])][: self.max_items]
        items: List[WorkItem] = []
        for start in range(0, len(ids), 200):
            batch = ",".join(ids[start : start + 200])
            data = await self.api.get(
                f"/{self._p}/_apis/wit/workitems?ids={batch}&errorPolicy=omit&{_API}"
            ) or {}
            items.extend(self._to_item(wi) for wi in data.get("value", []) if wi)
        return items

    async def list_sprints(self) -> List[Sprint]:
        data = await self.api.get(f"/{self._p}/{self._t}/_apis/work/teamsettings/iterations?{_API}") or {}
        frames = {"current": "active", "past": "closed", "future": "future"}
        return [
            Sprint(
                id=it.get("path", it.get("name")),
                name=it.get("name", "Iteration"),
                state=frames.get((it.get("attributes") or {}).get("timeFrame", ""), "future"),
                start=parse_dt((it.get("attributes") or {}).get("startDate")),
                end=parse_dt((it.get("attributes") or {}).get("finishDate")),
            )
            for it in data.get("value", [])
        ]

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        wi = await self.api.get(f"/{self._p}/_apis/wit/workitems/{int(item_id)}?{_API}")
        return self._to_item(wi) if isinstance(wi, dict) else None

    async def _resolve_state(self, work_item_type: str, target: str) -> str:
        data = await self.api.get(
            f"/{self._p}/_apis/wit/workitemtypes/{quote(work_item_type)}/states?{_API}"
        ) or {}
        states = data.get("value", [])
        wanted = target.strip().lower()
        for s in states:
            if s.get("name", "").lower() == wanted:
                return s["name"]
        normalized = normalize_state(target)
        for category in _CATEGORY_FOR.get(normalized, ()):
            for s in states:
                if s.get("category") == category:
                    return s["name"]
        options = ", ".join(s.get("name", "?") for s in states)
        raise NotSupported(f"no {work_item_type} state matches '{target}'; available: {options}")

    def _ops(self, values: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"op": "add", "path": f"/fields/{k}", "value": v} for k, v in values.items()]

    async def _json_patch(self, method: str, path: str, ops: List[Dict[str, Any]]) -> Dict[str, Any]:
        return await self.api.request(
            method,
            path,
            data=json.dumps(ops).encode(),
            headers={"Content-Type": "application/json-patch+json"},
        )

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        current = await self.get_item(item_id)
        if current is None:
            raise NotSupported(f"work item {item_id} not found")
        fields: Dict[str, Any] = {}
        if update.title is not None:
            fields["System.Title"] = update.title
        if update.description is not None:
            fields["System.Description"] = html.escape(update.description).replace("\n", "<br>")
        if update.assignee is not None:
            fields["System.AssignedTo"] = update.assignee
        if update.points is not None:
            fields[self.points_field] = update.points
        if update.priority is not None and update.priority in _PRIORITY_TO:
            fields["Microsoft.VSTS.Common.Priority"] = _PRIORITY_TO[update.priority]
        if update.sprint_id is not None:
            fields["System.IterationPath"] = update.sprint_id
        if update.status is not None:
            if normalize_state(update.status) is ItemState.BLOCKED:
                fields["System.Tags"] = "; ".join(sorted(set(current.labels) | {"Blocked"}))
            else:
                wi = await self.api.get(f"/{self._p}/_apis/wit/workitems/{int(item_id)}?fields=System.WorkItemType&{_API}") or {}
                wi_type = (wi.get("fields") or {}).get("System.WorkItemType", "Task")
                fields["System.State"] = await self._resolve_state(wi_type, update.status)
                if any(t.lower() == "blocked" for t in current.labels):
                    fields["System.Tags"] = "; ".join(t for t in current.labels if t.lower() != "blocked")
        result = await self._json_patch("PATCH", f"/{self._p}/_apis/wit/workitems/{int(item_id)}?{_API}", self._ops(fields))
        return self._to_item(result)

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        type_name = {
            ItemType.BUG: "Bug",
            ItemType.EPIC: "Epic",
            ItemType.FEATURE: "Feature",
            ItemType.STORY: self.story_type,
        }.get(draft.type, "Task")
        fields: Dict[str, Any] = {"System.Title": draft.title}
        if draft.description:
            fields["System.Description"] = html.escape(draft.description).replace("\n", "<br>")
        if draft.assignee:
            fields["System.AssignedTo"] = draft.assignee
        if draft.points is not None:
            fields[self.points_field] = draft.points
        if draft.priority in _PRIORITY_TO:
            fields["Microsoft.VSTS.Common.Priority"] = _PRIORITY_TO[draft.priority]  # type: ignore[index]
        if draft.sprint_id:
            fields["System.IterationPath"] = draft.sprint_id
        if draft.labels:
            fields["System.Tags"] = "; ".join(draft.labels)
        ops = self._ops(fields)
        if draft.parent_id:
            ops.append({
                "op": "add",
                "path": "/relations/-",
                "value": {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"{self.org_url}/_apis/wit/workItems/{draft.parent_id}"},
            })
        result = await self._json_patch("POST", f"/{self._p}/_apis/wit/workitems/${quote(type_name)}?{_API}", ops)
        return self._to_item(result)

    async def add_comment(self, item_id: str, text: str) -> None:
        await self.api.post(
            f"/{self._p}/_apis/wit/workItems/{int(item_id)}/comments?api-version=7.1-preview.4",
            json={"text": html.escape(text).replace("\n", "<br>")},
        )
