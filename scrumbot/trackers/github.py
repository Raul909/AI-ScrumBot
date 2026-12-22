"""GitHub Issues adapter.

Auth: ``GITHUB_TOKEN`` (fine-grained, Issues read/write). Scope: one repo
(``GITHUB_REPO=owner/name``) -- open issues plus those closed in the last 45 days.

GitHub has no native workflow states or estimates, so ScrumBot uses the common
label conventions: ``in progress`` / ``in review`` / ``blocked`` for state,
``points: 3`` (or ``sp:3``, ``3 pts``) for estimates, ``priority: high`` / ``P1``
for priority. Milestones are treated as sprints.
"""
from __future__ import annotations

import re
from datetime import timedelta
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
    parse_dt,
    utcnow,
)
from scrumbot.http import HttpApi
from scrumbot.trackers.base import NotSupported, Tracker

STATE_LABELS = {
    ItemState.IN_PROGRESS: "in progress",
    ItemState.IN_REVIEW: "in review",
    ItemState.BLOCKED: "blocked",
}
_POINTS = re.compile(r"^(?:points?|sp|estimate|size)\s*[:=]?\s*(\d+(?:\.\d+)?)$|^(\d+(?:\.\d+)?)\s*(?:pts?|points?|sp)$", re.I)
_PRIORITY_LABEL = re.compile(r"^(?:priority\s*[:/-]?\s*)?(critical|urgent|high|medium|low|p[0-4])$", re.I)


def _label_names(issue: Dict[str, Any]) -> List[str]:
    return [label["name"] if isinstance(label, dict) else str(label) for label in issue.get("labels", [])]


class GitHubTracker(Tracker):
    name = "github"
    capabilities = frozenset({"write", "comments", "sprints"})

    def __init__(self, api: HttpApi, repo: str, sprint_length_days: int = 14, max_issues: int = 500) -> None:
        if "/" not in repo:
            raise ValueError("GITHUB_REPO must look like 'owner/name'")
        self.api = api
        self.repo = repo
        self.sprint_length_days = sprint_length_days
        self.max_issues = max_issues

    async def aclose(self) -> None:
        await self.api.aclose()

    # --- mapping ------------------------------------------------------------------

    def _to_item(self, issue: Dict[str, Any]) -> WorkItem:
        labels = _label_names(issue)
        lowered = [label.lower() for label in labels]
        if issue.get("state") == "closed":
            state, status = ItemState.DONE, "Closed"
        else:
            state, status = ItemState.TODO, "Open"
            for label in labels:
                candidate = normalize_state(label)
                if candidate in (ItemState.BLOCKED, ItemState.IN_REVIEW, ItemState.IN_PROGRESS):
                    if state is ItemState.TODO or candidate is ItemState.BLOCKED:
                        state, status = candidate, label
        points = None
        priority = Priority.NONE
        for label in labels:
            if (m := _POINTS.match(label.strip())) is not None:
                points = float(m.group(1) or m.group(2))
            if (m := _PRIORITY_LABEL.match(label.strip())) is not None:
                priority = normalize_priority(m.group(1))
        native_type = ((issue.get("type") or {}).get("name") or "").lower()
        if "bug" in lowered or native_type == "bug":
            item_type = ItemType.BUG
        elif "epic" in lowered:
            item_type = ItemType.EPIC
        elif {"story", "feature", "enhancement"} & set(lowered) or native_type == "feature":
            item_type = ItemType.STORY
        else:
            item_type = ItemType.TASK
        assignees = issue.get("assignees") or ([issue["assignee"]] if issue.get("assignee") else [])
        milestone = issue.get("milestone") or {}
        return WorkItem(
            id=str(issue["number"]),
            key=f"#{issue['number']}",
            title=issue.get("title", ""),
            description=issue.get("body") or "",
            type=item_type,
            status=status,
            state=state,
            assignee=assignees[0]["login"] if assignees else None,
            priority=priority,
            points=points,
            sprint_id=str(milestone["number"]) if milestone.get("number") else None,
            labels=labels,
            created_at=parse_dt(issue.get("created_at")),
            updated_at=parse_dt(issue.get("updated_at")),
            done_at=parse_dt(issue.get("closed_at")),
            url=issue.get("html_url"),
        )

    # --- reads ----------------------------------------------------------------------

    async def _issues(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        page = 1
        while len(results) < self.max_issues:
            batch = await self.api.get(
                f"/repos/{self.repo}/issues", params={**params, "per_page": 100, "page": page}
            ) or []
            results.extend(i for i in batch if "pull_request" not in i)
            if len(batch) < 100:
                break
            page += 1
        return results

    async def list_items(self) -> List[WorkItem]:
        since = (utcnow() - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        open_issues = await self._issues({"state": "open"})
        closed = await self._issues({"state": "closed", "since": since})
        return [self._to_item(i) for i in open_issues + closed]

    async def list_sprints(self) -> List[Sprint]:
        milestones = await self.api.get(
            f"/repos/{self.repo}/milestones",
            params={"state": "all", "sort": "due_on", "direction": "desc", "per_page": 20},
        ) or []
        now = utcnow()
        length = timedelta(days=self.sprint_length_days)
        dated_open = sorted(
            (m for m in milestones if m.get("state") == "open" and m.get("due_on")),
            key=lambda m: m["due_on"],
        )
        active = next((m for m in dated_open if parse_dt(m["due_on"]) >= now - timedelta(days=1)), None)
        if active is None and dated_open:
            active = dated_open[-1]
        sprints = []
        for m in milestones:
            end = parse_dt(m.get("due_on"))
            if m.get("state") == "closed":
                state = "closed"
            elif active is not None and m["number"] == active["number"]:
                state = "active"
            else:
                state = "future"
            sprints.append(
                Sprint(
                    id=str(m["number"]),
                    name=m.get("title", f"Milestone {m['number']}"),
                    goal=m.get("description") or "",
                    state=state,
                    start=(end - length) if end else None,
                    end=end,
                )
            )
        return sprints

    async def get_item(self, item_id: str) -> Optional[WorkItem]:
        issue = await self.api.get(f"/repos/{self.repo}/issues/{item_id.lstrip('#')}")
        return self._to_item(issue) if isinstance(issue, dict) else None

    # --- writes ---------------------------------------------------------------------

    def _labels_for(self, current: List[str], update: WorkItemUpdate) -> Optional[List[str]]:
        labels = list(current)
        changed = False
        if update.status is not None:
            target = normalize_state(update.status)
            workflow = {v for v in STATE_LABELS.values()}
            labels = [label for label in labels if label.lower() not in workflow]
            if target in STATE_LABELS:
                labels.append(STATE_LABELS[target])
            changed = True
        if update.points is not None:
            labels = [label for label in labels if not _POINTS.match(label.strip())]
            labels.append(f"points: {update.points:g}")
            changed = True
        if update.priority is not None:
            labels = [label for label in labels if not _PRIORITY_LABEL.match(label.strip())]
            if update.priority is not Priority.NONE:
                labels.append(f"priority: {update.priority.value}")
            changed = True
        return labels if changed else None

    async def update_item(self, item_id: str, update: WorkItemUpdate) -> WorkItem:
        number = item_id.lstrip("#")
        issue = await self.api.get(f"/repos/{self.repo}/issues/{number}")
        if not isinstance(issue, dict):
            raise NotSupported(f"issue {item_id} not found")
        body: Dict[str, Any] = {}
        if update.title is not None:
            body["title"] = update.title
        if update.description is not None:
            body["body"] = update.description
        if update.assignee is not None:
            body["assignees"] = [update.assignee] if update.assignee else []
        if update.sprint_id is not None:
            body["milestone"] = int(update.sprint_id) if update.sprint_id else None
        if update.status is not None:
            body["state"] = "closed" if normalize_state(update.status) is ItemState.DONE else "open"
        labels = self._labels_for(_label_names(issue), update)
        if labels is not None:
            body["labels"] = labels
        result = await self.api.patch(f"/repos/{self.repo}/issues/{number}", json=body)
        return self._to_item(result)

    async def create_item(self, draft: WorkItemDraft) -> WorkItem:
        labels = list(draft.labels)
        if draft.type is ItemType.BUG:
            labels.append("bug")
        if draft.points is not None:
            labels.append(f"points: {draft.points:g}")
        if draft.priority and draft.priority is not Priority.NONE:
            labels.append(f"priority: {draft.priority.value}")
        body: Dict[str, Any] = {"title": draft.title, "body": draft.description, "labels": labels}
        if draft.assignee:
            body["assignees"] = [draft.assignee]
        if draft.sprint_id:
            body["milestone"] = int(draft.sprint_id)
        result = await self.api.post(f"/repos/{self.repo}/issues", json=body)
        return self._to_item(result)

    async def add_comment(self, item_id: str, text: str) -> None:
        await self.api.post(f"/repos/{self.repo}/issues/{item_id.lstrip('#')}/comments", json={"body": text})
