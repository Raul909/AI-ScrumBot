"""Jira Cloud adapter (REST API v3).

Auth: ``JIRA_EMAIL`` + ``JIRA_API_TOKEN`` (basic), or a bearer token alone.
Scope: ``JIRA_JQL`` if set, otherwise every open issue in ``JIRA_PROJECT_KEY``
plus issues resolved in the last 45 days. Sprints are read from the issues'
sprint field, so no board id is required.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from scrumbot.core.models import (
    ItemState,
    ItemType,
    Priority,
    Sprint,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    normalize_priority,
    normalize_state,
    normalize_type,
    parse_date,
    parse_dt,
)
from scrumbot.http import HttpApi
from scrumbot.trackers.base import NotSupported, Tracker

_CATEGORY = {"new": ItemState.TODO, "indeterminate": ItemState.IN_PROGRESS, "done": ItemState.DONE}
_PRIORITY_NAMES = {
    Priority.CRITICAL: "Highest",
    Priority.HIGH: "High",
    Priority.MEDIUM: "Medium",
    Priority.LOW: "Low",
}
_TYPE_NAMES = {
    ItemType.EPIC: "Epic",
    ItemType.STORY: "Story",
    ItemType.BUG: "Bug",
    ItemType.SUBTASK: "Subtask",
}


def adf_to_text(node: Any) -> str:
    """Flatten Atlassian Document Format into plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = adf_to_text(node.get("content", []))
    if node.get("type") in ("paragraph", "heading", "listItem", "codeBlock", "blockquote"):
        return inner.strip("\n") + "\n"
    return inner


def text_to_adf(text: str) -> Dict[str, Any]:
    paragraphs = [line for line in (text or "").splitlines() if line.strip()]
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]} for line in paragraphs
        ]
        or [{"type": "paragraph", "content": []}],
    }


class JiraTracker(Tracker):
    name = "jira"
    capabilities = frozenset({"write", "comments", "sprints"})

    def __init__(
        self,
        api: HttpApi,
        *,
        base_url: str,
        project_key: Optional[str] = None,
        jql: Optional[str] = None,
        points_field: str = "customfield_10016",
        sprint_field: str = "customfield_10020",
        flagged_field: str = "customfield_10021",
        max_issues: int = 500,
    ) -> None:
        if not (jql or project_key):
            raise ValueError("Jira needs JIRA_PROJECT_KEY or JIRA_JQL")
        self.api = api
        self.base_url = base_url.rstrip("/")
        self.project_key = project_key
        self.jql = jql or (
            f'project = "{project_key}" AND (statusCategory != Done OR resolved >= -45d) '
            "ORDER BY updated DESC"
        )
        self.points_field = points_field
        self.sprint_field = sprint_field
        self.flagged_field = flagged_field
        self.max_issues = max_issues
        self._sprints: Dict[str, Sprint] = {}

    @property
    def _fields(self) -> List[str]:
        return [
            "summary", "description", "status", "assignee", "priority", "issuetype", "parent",
            "labels", "created", "updated", "resolutiondate", "duedate",
            "statuscategorychangedate", self.points_field, self.sprint_field, self.flagged_field,
        ]

    async def aclose(self) -> None:
        await self.api.aclose()

    # --- mapping ------------------------------------------------------------------

    def _sprint_of(self, fields: Dict[str, Any]) -> Optional[str]:
        raw = fields.get(self.sprint_field) or []
        if isinstance(raw, dict):
            raw = [raw]
        chosen = None
        for entry in raw:
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            state = str(entry.get("state", "")).lower()
            sprint = Sprint(
                id=str(entry["id"]),
                name=entry.get("name", f"Sprint {entry['id']}"),
                goal=entry.get("goal") or "",
                state=state if state in ("active", "closed", "future") else "future",
                start=parse_dt(entry.get("startDate")),
                end=parse_dt(entry.get("endDate") or entry.get("completeDate")),
            )
            self._sprints[sprint.id] = sprint
            if chosen is None or sprint.state == "active" or self._sprints[chosen].state != "active":
                chosen = sprint.id
        return chosen

    def _to_item(self, issue: Dict[str, Any]) -> WorkItem:
        f = issue.get("fields", {})
        status = f.get("status") or {}
        status_name = status.get("name", "To Do")
        category = (status.get("statusCategory") or {}).get("key")
        state = normalize_state(status_name)
        if state is not ItemState.BLOCKED and state is not ItemState.IN_REVIEW:
            state = _CATEGORY.get(category, state)
        if f.get(self.flagged_field) and state is not ItemState.DONE:
            state = ItemState.BLOCKED
        changed = parse_dt(f.get("statuscategorychangedate"))
        issue_type = f.get("issuetype") or {}
        item_type = ItemType.SUBTASK if issue_type.get("subtask") else normalize_type(issue_type.get("name"))
        return WorkItem(
            id=str(issue.get("id")),
            key=issue.get("key"),
            title=f.get("summary") or issue.get("key", ""),
            description=adf_to_text(f.get("description")).strip(),
            type=item_type,
            status=status_name,
            state=state,
            assignee=(f.get("assignee") or {}).get("displayName"),
            priority=normalize_priority((f.get("priority") or {}).get("name")),
            points=f.get(self.points_field),
            sprint_id=self._sprint_of(f),
            parent_id=(f.get("parent") or {}).get("key"),
            labels=f.get("labels") or [],
            created_at=parse_dt(f.get("created")),
            updated_at=parse_dt(f.get("updated")),
            started_at=changed if state.is_active else None,
            done_at=parse_dt(f.get("resolutiondate")) or (changed if state is ItemState.DONE else None),
            due_date=parse_date(f.get("duedate")),
            url=f"{self.base_url}/browse/{issue.get('key')}",
        )

    # --- reads ----------------------------------------------------------------------

    async def list_items(self) -> List[WorkItem]:
        self._sprints.clear()
        items: List[WorkItem] = []
        token: Optional[str] = None
        while len(items) < self.max_issues:
            body: Dict[str, Any] = {"jql": self.jql, "fields": self._fields, "maxResults": 100}
            if token:
                body["nextPageToken"] = token
            page = await self.api.post("/rest/api/3/search/jql", json=body) or {}
            items.extend(self._to_item(issue) for issue in page.get("issues", []))
            token = page.get("nextPageToken")
            if page.get("isLast", True) or not token:
                break
        return items

    async def list_sprints(self) -> List[Sprint]:
        if not self._sprints:
            await self.list_items()
        return list(self._sprints.values())

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        issue = await self.api.get(
            f"/rest/api/3/issue/{item_id}", params={"fields": ",".join(self._fields)}
        )
        return self._to_item(issue) if isinstance(issue, dict) else None

    # --- writes ---------------------------------------------------------------------

    async def _account_id(self, person: str) -> Optional[str]:
        users = await self.api.get("/rest/api/3/user/search", params={"query": person})
        if not users:
            raise NotSupported(f"no Jira user matches '{person}'")
        return users[0].get("accountId")

    async def _transition(self, key: str, target: str) -> None:
        data = await self.api.get(f"/rest/api/3/issue/{key}/transitions") or {}
        transitions = data.get("transitions", [])
        wanted = target.strip().lower()
        match = next(
            (
                t
                for t in transitions
                if t.get("name", "").lower() == wanted
                or (t.get("to") or {}).get("name", "").lower() == wanted
            ),
            None,
        )
        if match is None:
            state = normalize_state(target)
            match = next(
                (t for t in transitions if normalize_state((t.get("to") or {}).get("name")) is state),
                None,
            )
        if match is None:
            options = ", ".join(sorted({(t.get("to") or {}).get("name", "?") for t in transitions}))
            raise NotSupported(f"cannot move {key} to '{target}'; available: {options or 'none'}")
        await self.api.post(f"/rest/api/3/issue/{key}/transitions", json={"transition": {"id": match["id"]}})

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        fields: Dict[str, Any] = {}
        if update.title is not None:
            fields["summary"] = update.title
        if update.description is not None:
            fields["description"] = text_to_adf(update.description)
        if update.points is not None:
            fields[self.points_field] = update.points
        if update.priority is not None and update.priority in _PRIORITY_NAMES:
            fields["priority"] = {"name": _PRIORITY_NAMES[update.priority]}
        if update.assignee is not None:
            fields["assignee"] = {"accountId": await self._account_id(update.assignee) if update.assignee else None}
        if fields:
            await self.api.put(f"/rest/api/3/issue/{item_id}", json={"fields": fields})
        if update.sprint_id:
            await self.api.post(f"/rest/agile/1.0/sprint/{update.sprint_id}/issue", json={"issues": [item_id]})
        if update.status is not None:
            await self._transition(item_id, update.status)
        item = await self.get_item(item_id)
        if item is None:
            raise NotSupported(f"{item_id} not found after update")
        return item

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        if not self.project_key:
            raise NotSupported("set JIRA_PROJECT_KEY to create issues")
        fields: Dict[str, Any] = {
            "project": {"key": self.project_key},
            "summary": draft.title,
            "issuetype": {"name": _TYPE_NAMES.get(draft.type, "Task")},
        }
        if draft.description:
            fields["description"] = text_to_adf(draft.description)
        if draft.labels:
            fields["labels"] = draft.labels
        if draft.priority in _PRIORITY_NAMES:
            fields["priority"] = {"name": _PRIORITY_NAMES[draft.priority]}  # type: ignore[index]
        if draft.points is not None:
            fields[self.points_field] = draft.points
        if draft.parent_id:
            fields["parent"] = {"key": draft.parent_id}
        if draft.assignee:
            fields["assignee"] = {"accountId": await self._account_id(draft.assignee)}
        created = await self.api.post("/rest/api/3/issue", json={"fields": fields}) or {}
        key = created.get("key") or created.get("id")
        if draft.sprint_id and key:
            await self.api.post(f"/rest/agile/1.0/sprint/{draft.sprint_id}/issue", json={"issues": [key]})
        item = await self.get_item(str(key))
        if item is None:
            raise NotSupported("issue created but could not be read back")
        return item

    async def add_comment(self, item_id: str, text: str) -> None:
        await self.api.post(f"/rest/api/3/issue/{item_id}/comment", json={"body": text_to_adf(text)})
