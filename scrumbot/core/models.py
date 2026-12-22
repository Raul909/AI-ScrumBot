"""Platform-neutral domain model.

Every tracker adapter (Jira, Linear, GitHub, Azure Boards, the custom DevOps API,
the built-in local board) maps its native objects into these types, so the brain,
the analytics and every chat surface work identically regardless of where the
team's work actually lives.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional

from pydantic import BaseModel, Field


class ItemState(str, Enum):
    """Normalised workflow category. Raw status names map onto one of these."""

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    BLOCKED = "blocked"
    DONE = "done"

    @property
    def is_active(self) -> bool:
        """Work that has started but is not finished (counts toward WIP)."""
        return self in (ItemState.IN_PROGRESS, ItemState.IN_REVIEW, ItemState.BLOCKED)


class ItemType(str, Enum):
    EPIC = "epic"
    FEATURE = "feature"
    STORY = "story"
    TASK = "task"
    BUG = "bug"
    SUBTASK = "subtask"
    OTHER = "other"


class Priority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"

    @property
    def rank(self) -> int:
        """Sort key: lower is more important."""
        return _PRIORITY_RANK[self]


_PRIORITY_RANK = {
    Priority.CRITICAL: 0,
    Priority.HIGH: 1,
    Priority.MEDIUM: 2,
    Priority.LOW: 3,
    Priority.NONE: 4,
}

CANONICAL_STATUS = {
    ItemState.TODO: "To Do",
    ItemState.IN_PROGRESS: "In Progress",
    ItemState.IN_REVIEW: "In Review",
    ItemState.BLOCKED: "Blocked",
    ItemState.DONE: "Done",
}


class WorkItem(BaseModel):
    """A unit of work on any board: epic, story, task, bug..."""

    id: str
    key: Optional[str] = None  # human-facing key, e.g. "PROJ-123" or "#42"
    title: str
    description: str = ""
    type: ItemType = ItemType.TASK
    status: str = "To Do"  # raw status name as the tracker shows it
    state: ItemState = ItemState.TODO  # normalised category
    assignee: Optional[str] = None
    priority: Priority = Priority.NONE
    points: Optional[float] = None
    sprint_id: Optional[str] = None
    parent_id: Optional[str] = None
    labels: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    done_at: Optional[datetime] = None
    due_date: Optional[date] = None
    url: Optional[str] = None

    @property
    def ref(self) -> str:
        """The identifier humans use (key when available, otherwise id)."""
        return self.key or self.id

    @property
    def is_open(self) -> bool:
        return self.state is not ItemState.DONE

    def brief(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Compact, token-friendly representation for tools and APIs."""
        data: Dict[str, Any] = {
            "key": self.ref,
            "title": self.title,
            "type": self.type.value,
            "status": self.status,
            "state": self.state.value,
            "assignee": self.assignee or "unassigned",
        }
        if self.points is not None:
            data["points"] = self.points
        if self.priority is not Priority.NONE:
            data["priority"] = self.priority.value
        if self.due_date:
            data["due"] = self.due_date.isoformat()
        idle = days_since(self.updated_at, now)
        if idle is not None and self.is_open:
            data["days_since_update"] = idle
        if self.url:
            data["url"] = self.url
        return data


class Sprint(BaseModel):
    """A time-box (Jira sprint, Linear cycle, GitHub milestone, Azure iteration)."""

    id: str
    name: str
    goal: str = ""
    state: str = "active"  # future | active | closed
    start: Optional[datetime] = None
    end: Optional[datetime] = None

    def is_active_at(self, now: datetime) -> bool:
        if self.state == "active":
            return True
        if self.state == "closed":
            return False
        return bool(self.start and self.end and self.start <= now <= self.end)


class WorkItemDraft(BaseModel):
    """Fields for creating an item. Adapters ignore what they can't express."""

    title: str
    description: str = ""
    type: ItemType = ItemType.TASK
    assignee: Optional[str] = None
    points: Optional[float] = None
    priority: Optional[Priority] = None
    parent_id: Optional[str] = None
    sprint_id: Optional[str] = None
    labels: List[str] = Field(default_factory=list)


class WorkItemUpdate(BaseModel):
    """A partial update. ``None`` means "leave unchanged"."""

    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    assignee: Optional[str] = None
    points: Optional[float] = None
    priority: Optional[Priority] = None
    sprint_id: Optional[str] = None

    def is_empty(self) -> bool:
        return all(value is None for value in self.model_dump().values())


# --- normalisation helpers ----------------------------------------------------

_BLOCKED = re.compile(r"block|imped|on[ -]?hold|waiting|stuck")
_DONE = re.compile(
    r"\b(done|closed|resolved|complete|completed|finish|finished|fixed|delivered|live|"
    r"shipped|released|merged|deployed|"
    r"cancel+ed|canceled|won'?t (do|fix)|rejected|archived|duplicate)\b"
)
_REVIEW = re.compile(r"review|\bqa\b|\btest|verif|staging|\buat\b|acceptance")
_TODO = re.compile(
    r"not started|\bready\b|\bto ?do\b|backlog|\bopen\b|\bnew\b|triage|selected|"
    r"planned|icebox|proposed|unstarted"
)
_PROGRESS = re.compile(r"progress|doing|started|active|\bdev|develop|\bwip\b|implement|working")


def normalize_state(status: Optional[str], overrides: Optional[Mapping[str, Any]] = None) -> ItemState:
    """Map a raw tracker status name onto an :class:`ItemState`.

    ``overrides`` (from the team profile's ``status_map``) wins; otherwise a
    keyword heuristic that covers the default workflows of the common trackers.
    """
    raw = (status or "").strip().lower()
    if overrides:
        for name, state in overrides.items():
            if name.strip().lower() == raw:
                return ItemState(state)
    if not raw:
        return ItemState.TODO
    if _BLOCKED.search(raw):
        return ItemState.BLOCKED
    if _DONE.search(raw):
        return ItemState.DONE
    if _REVIEW.search(raw):
        return ItemState.IN_REVIEW
    if _TODO.search(raw):
        return ItemState.TODO
    if _PROGRESS.search(raw):
        return ItemState.IN_PROGRESS
    return ItemState.TODO


_PRIORITY_WORDS = {
    "critical": Priority.CRITICAL,
    "blocker": Priority.CRITICAL,
    "highest": Priority.CRITICAL,
    "urgent": Priority.CRITICAL,
    "p0": Priority.CRITICAL,
    "high": Priority.HIGH,
    "major": Priority.HIGH,
    "p1": Priority.HIGH,
    "medium": Priority.MEDIUM,
    "normal": Priority.MEDIUM,
    "p2": Priority.MEDIUM,
    "low": Priority.LOW,
    "lowest": Priority.LOW,
    "minor": Priority.LOW,
    "trivial": Priority.LOW,
    "p3": Priority.LOW,
    "p4": Priority.LOW,
}


def normalize_priority(value: Any) -> Priority:
    """Map a priority name (or Priority) onto :class:`Priority`."""
    if isinstance(value, Priority):
        return value
    if value is None:
        return Priority.NONE
    text = str(value).strip().lower()
    if text in Priority._value2member_map_:
        return Priority(text)
    for word, priority in _PRIORITY_WORDS.items():
        if re.search(rf"\b{word}\b", text):
            return priority
    return Priority.NONE


_TYPE_WORDS = {
    "epic": ItemType.EPIC,
    "feature": ItemType.FEATURE,
    "story": ItemType.STORY,
    "user story": ItemType.STORY,
    "product backlog item": ItemType.STORY,
    "requirement": ItemType.STORY,
    "bug": ItemType.BUG,
    "defect": ItemType.BUG,
    "issue": ItemType.TASK,
    "task": ItemType.TASK,
    "sub-task": ItemType.SUBTASK,
    "subtask": ItemType.SUBTASK,
}


def normalize_type(value: Any) -> ItemType:
    """Map a tracker's issue-type name onto :class:`ItemType`."""
    if isinstance(value, ItemType):
        return value
    text = str(value or "").strip().lower()
    if text in ItemType._value2member_map_:
        return ItemType(text)
    return _TYPE_WORDS.get(text, ItemType.OTHER if text else ItemType.TASK)


def parse_dt(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp (or date) into an aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Jira emits "+0000" offsets, which fromisoformat only accepts on 3.11+.
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_date(value: Any) -> Optional[date]:
    parsed = parse_dt(value)
    return parsed.date() if parsed else None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def days_since(moment: Optional[datetime], now: Optional[datetime] = None) -> Optional[int]:
    """Whole days elapsed since ``moment`` (``None`` when unknown)."""
    if moment is None:
        return None
    delta = (now or utcnow()) - moment
    return max(0, int(delta.total_seconds() // 86400))
