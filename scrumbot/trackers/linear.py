"""Linear adapter (GraphQL API).

Auth: ``LINEAR_API_KEY``. Scope: one team (``LINEAR_TEAM_KEY``, e.g. ``ENG``) --
all open issues plus those completed in the last 45 days. Cycles map to sprints.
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
    normalize_state,
    parse_date,
    parse_dt,
    utcnow,
)
from scrumbot.http import HttpApi, IntegrationError
from scrumbot.trackers.base import NotSupported, Tracker

_STATE_TYPES = {
    "triage": ItemState.TODO,
    "backlog": ItemState.TODO,
    "unstarted": ItemState.TODO,
    "started": ItemState.IN_PROGRESS,
    "completed": ItemState.DONE,
    "canceled": ItemState.DONE,
}
_PRIORITY_FROM = {1: Priority.CRITICAL, 2: Priority.HIGH, 3: Priority.MEDIUM, 4: Priority.LOW}
_PRIORITY_TO = {v: k for k, v in _PRIORITY_FROM.items()}

_ISSUE_FIELDS = """
  id identifier title description url priority estimate dueDate
  createdAt updatedAt startedAt completedAt canceledAt
  state { name type }
  assignee { name displayName }
  cycle { id }
  parent { identifier }
  labels { nodes { name } }
"""

_ISSUES = (
    """
query Issues($teamKey: String!, $after: String) {
  issues(first: 100, after: $after, filter: {
    team: { key: { eq: $teamKey } },
    or: [
      { completedAt: { null: true }, canceledAt: { null: true } },
      { completedAt: { gt: "-P45D" } }
    ]
  }) {
    nodes { %s }
    pageInfo { hasNextPage endCursor }
  }
}"""
    % _ISSUE_FIELDS
)

_TEAM = """
query Team($teamKey: String!) {
  teams(filter: { key: { eq: $teamKey } }) {
    nodes {
      id
      activeCycle { id }
      states { nodes { id name type } }
      cycles(first: 30, filter: { endsAt: { gt: "-P60D" } }) {
        nodes { id number name startsAt endsAt completedAt }
      }
    }
  }
}"""


class LinearTracker(Tracker):
    name = "linear"
    capabilities = frozenset({"write", "comments", "sprints"})

    def __init__(self, api: HttpApi, team_key: str, max_issues: int = 500) -> None:
        self.api = api
        self.team_key = team_key
        self.max_issues = max_issues
        self._team: Optional[Dict[str, Any]] = None

    async def aclose(self) -> None:
        await self.api.aclose()

    async def _gql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        result = await self.api.post("", json={"query": query, "variables": variables}) or {}
        if result.get("errors"):
            message = "; ".join(e.get("message", "?") for e in result["errors"])
            raise IntegrationError(f"linear: {message}")
        return result.get("data") or {}

    async def _team_info(self, refresh: bool = False) -> Dict[str, Any]:
        if self._team is None or refresh:
            data = await self._gql(_TEAM, {"teamKey": self.team_key})
            nodes = (data.get("teams") or {}).get("nodes") or []
            if not nodes:
                raise NotSupported(f"Linear team '{self.team_key}' not found")
            self._team = nodes[0]
        return self._team

    def _to_item(self, node: Dict[str, Any]) -> WorkItem:
        state_info = node.get("state") or {}
        name = state_info.get("name", "Todo")
        state = _STATE_TYPES.get(state_info.get("type", ""), normalize_state(name))
        by_name = normalize_state(name)
        if state is ItemState.IN_PROGRESS and by_name in (ItemState.IN_REVIEW, ItemState.BLOCKED):
            state = by_name
        labels = [label["name"] for label in (node.get("labels") or {}).get("nodes", [])]
        if any(label.lower() == "blocked" for label in labels) and state is not ItemState.DONE:
            state = ItemState.BLOCKED
        lowered = {label.lower() for label in labels}
        item_type = ItemType.BUG if "bug" in lowered else ItemType.STORY if {"story", "feature"} & lowered else ItemType.TASK
        if node.get("parent") is not None and item_type is ItemType.TASK:
            item_type = ItemType.SUBTASK
        assignee = node.get("assignee") or {}
        return WorkItem(
            id=node["id"],
            key=node.get("identifier"),
            title=node.get("title", ""),
            description=node.get("description") or "",
            type=item_type,
            status=name,
            state=state,
            assignee=assignee.get("displayName") or assignee.get("name"),
            priority=_PRIORITY_FROM.get(node.get("priority") or 0, Priority.NONE),
            points=node.get("estimate"),
            sprint_id=(node.get("cycle") or {}).get("id"),
            parent_id=(node.get("parent") or {}).get("identifier"),
            labels=labels,
            created_at=parse_dt(node.get("createdAt")),
            updated_at=parse_dt(node.get("updatedAt")),
            started_at=parse_dt(node.get("startedAt")),
            done_at=parse_dt(node.get("completedAt") or node.get("canceledAt")),
            due_date=parse_date(node.get("dueDate")),
            url=node.get("url"),
        )

    async def list_items(self) -> List[WorkItem]:
        items: List[WorkItem] = []
        after: Optional[str] = None
        while len(items) < self.max_issues:
            data = await self._gql(_ISSUES, {"teamKey": self.team_key, "after": after})
            issues = data.get("issues") or {}
            items.extend(self._to_item(n) for n in issues.get("nodes", []))
            page = issues.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
        return items

    async def list_sprints(self) -> List[Sprint]:
        team = await self._team_info(refresh=True)
        active_id = (team.get("activeCycle") or {}).get("id")
        now = utcnow()
        sprints = []
        for c in (team.get("cycles") or {}).get("nodes", []):
            end = parse_dt(c.get("endsAt"))
            if c["id"] == active_id:
                state = "active"
            elif c.get("completedAt") or (end is not None and end < now):
                state = "closed"
            else:
                state = "future"
            sprints.append(
                Sprint(
                    id=c["id"],
                    name=c.get("name") or f"Cycle {c.get('number')}",
                    state=state,
                    start=parse_dt(c.get("startsAt")),
                    end=end,
                )
            )
        return sprints

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        data = await self._gql(
            "query Issue($id: String!) { issue(id: $id) { %s } }" % _ISSUE_FIELDS, {"id": item_id}
        )
        node = data.get("issue")
        return self._to_item(node) if node else None

    async def _state_id(self, target: str) -> str:
        team = await self._team_info()
        states = (team.get("states") or {}).get("nodes", [])
        wanted = target.strip().lower()
        for s in states:
            if s["name"].lower() == wanted:
                return s["id"]
        normalized = normalize_state(target)
        for s in states:
            if _STATE_TYPES.get(s["type"]) is normalized and s["type"] != "canceled":
                return s["id"]
        options = ", ".join(s["name"] for s in states)
        raise NotSupported(f"no Linear state matches '{target}'; available: {options}")

    async def _user_id(self, person: str) -> str:
        data = await self._gql(
            """query Users($q: String!) { users(first: 1, filter: { or: [
                 { name: { containsIgnoreCase: $q } }, { displayName: { containsIgnoreCase: $q } },
                 { email: { eqIgnoreCase: $q } } ] }) { nodes { id } } }""",
            {"q": person},
        )
        nodes = (data.get("users") or {}).get("nodes") or []
        if not nodes:
            raise NotSupported(f"no Linear user matches '{person}'")
        return nodes[0]["id"]

    async def _input(self, title=None, description=None, status=None, assignee=None,
                     points=None, priority=None, sprint_id=None) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        if title is not None:
            data["title"] = title
        if description is not None:
            data["description"] = description
        if status is not None:
            data["stateId"] = await self._state_id(status)
        if assignee is not None:
            data["assigneeId"] = await self._user_id(assignee) if assignee else None
        if points is not None:
            data["estimate"] = int(points)
        if priority is not None:
            data["priority"] = _PRIORITY_TO.get(priority, 0)
        if sprint_id is not None:
            data["cycleId"] = sprint_id or None
        return data

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        current = await self.get_item(item_id)
        if current is None:
            raise NotSupported(f"Linear issue {item_id} not found")
        data = await self._input(
            update.title, update.description, update.status, update.assignee,
            update.points, update.priority, update.sprint_id,
        )
        result = await self._gql(
            "mutation U($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input)"
            " { success issue { %s } } }" % _ISSUE_FIELDS,
            {"id": current.id, "input": data},
        )
        return self._to_item(result["issueUpdate"]["issue"])

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        team = await self._team_info()
        data = await self._input(
            draft.title, draft.description or None, None, draft.assignee,
            draft.points, draft.priority, draft.sprint_id,
        )
        data["teamId"] = team["id"]
        if draft.parent_id:
            parent = await self.get_item(draft.parent_id)
            if parent is not None:
                data["parentId"] = parent.id
        result = await self._gql(
            "mutation C($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { %s } } }"
            % _ISSUE_FIELDS,
            {"input": data},
        )
        return self._to_item(result["issueCreate"]["issue"])

    async def add_comment(self, item_id: str, text: str) -> None:
        current = await self.get_item(item_id)
        if current is None:
            raise NotSupported(f"Linear issue {item_id} not found")
        await self._gql(
            "mutation M($input: CommentCreateInput!) { commentCreate(input: $input) { success } }",
            {"input": {"issueId": current.id, "body": text}},
        )
