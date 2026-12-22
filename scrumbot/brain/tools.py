"""The agent's hands and eyes.

Tools are built by a factory over injected services (no globals), return
compact JSON-able dicts (token-efficient, easy for any model to read), and never
raise: failures come back as ``{"error": ...}`` so the agent can explain them.
Write tools go through the :class:`~scrumbot.brain.guard.ActionGuard` and are not
even registered in read-only mode.
"""
from __future__ import annotations

import functools
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Awaitable, Callable, Dict, List, Optional

from langchain_core.tools import BaseTool, tool

from scrumbot.brain.context import current_context
from scrumbot.brain.guard import ActionGuard
from scrumbot.core import analytics
from scrumbot.core.board import Board
from scrumbot.core.models import (
    ItemState,
    WorkItem,
    WorkItemDraft,
    WorkItemUpdate,
    normalize_priority,
    normalize_state,
    normalize_type,
    utcnow,
)
from scrumbot.memory.store import TeamMemory, has_blocker
from scrumbot.team import TeamProfile

logger = logging.getLogger(__name__)


@dataclass
class BrainServices:
    board: Board
    team: TeamProfile
    memory: TeamMemory
    guard: ActionGuard
    chat_history: Any = None  # scrumbot.memory.chat_history.ChatHistory
    council: Any = None  # scrumbot.brain.council.Council


def _safe(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - surfaced to the agent, not raised
            logger.warning("Tool %s failed: %s", fn.__name__, exc)
            return {"error": str(exc) or exc.__class__.__name__}

    return wrapper


def _parse_day(value: str, default: date) -> date:
    value = (value or "").strip().lower()
    if not value or value == "today":
        return default
    if value == "yesterday":
        return date.fromordinal(default.toordinal() - 1)
    return date.fromisoformat(value)


def build_tools(svc: BrainServices) -> List[BaseTool]:
    board, team, memory, guard = svc.board, svc.team, svc.memory, svc.guard
    tracker = board.tracker

    def speaker() -> Optional[str]:
        ctx = current_context()
        member = team.resolve_speaker(ctx.platform, ctx.user_id, ctx.user_name)
        return member.name if member else ctx.user_name

    def person_matches(assignee: Optional[str], query: str) -> bool:
        if not assignee:
            return False
        wanted = (team.canonical_name(query) or query).lower()
        actual = (team.canonical_name(assignee) or assignee).lower()
        return actual == wanted or query.lower() in assignee.lower()

    async def require_item(ref: str) -> WorkItem:
        item = await board.find_item(ref)
        if item is None:
            raise LookupError(f"no work item '{ref}' on the {tracker.name} board")
        return item

    # --- reading the board -----------------------------------------------------

    @tool
    @_safe
    async def sprint_health() -> Dict[str, Any]:
        """Live sprint (or Kanban) health: progress vs time, health score 0-100, detected
        risks with evidence and suggested actions, workload per person, and items finished
        in the last 24h. Call this first for any status, risk or 'how are we doing' question."""
        report = await board.report()
        data = report.model_dump(mode="json", exclude={"workload"})
        data["workload"] = [w.model_dump() for w in report.workload if w.open_items or w.active]
        return data

    @tool
    @_safe
    async def list_work_items(
        scope: str = "sprint",
        state: str = "",
        assignee: str = "",
        item_type: str = "",
        text: str = "",
        limit: int = 25,
    ) -> Dict[str, Any]:
        """Search work items.
        scope: 'sprint' (current sprint, or current work for Kanban), 'backlog' (open items not in the sprint) or 'all'.
        state: comma list of todo, in_progress, in_review, blocked, done, or 'open'/'active'.
        assignee: a name/handle, 'me' (the person talking) or 'unassigned'.
        item_type: epic, feature, story, task, bug, subtask. text: words to match in key/title/description."""
        data = await board.data()
        sprint, sprint_scope = analytics.select_scope(data.items, data.sprints)
        if scope == "sprint":
            items = sprint_scope
        elif scope == "backlog":
            items = [i for i in data.items if i.is_open and (sprint is None or i.sprint_id != sprint.id)]
        else:
            items = list(data.items)

        if state:
            wanted = {s.strip().lower() for s in state.split(",") if s.strip()}
            if "open" in wanted:
                items = [i for i in items if i.is_open]
            elif "active" in wanted:
                items = [i for i in items if i.state.is_active]
            else:
                states = {normalize_state(s) if s not in ItemState._value2member_map_ else ItemState(s) for s in wanted}
                items = [i for i in items if i.state in states]
        if assignee:
            who = assignee.strip().lower()
            if who == "unassigned":
                items = [i for i in items if not i.assignee]
            else:
                target = speaker() if who in ("me", "myself", "i") else assignee
                if not target:
                    return {"error": "I don't know who 'me' is on this platform; ask for a name."}
                items = [i for i in items if person_matches(i.assignee, target)]
        if item_type:
            kind = normalize_type(item_type)
            items = [i for i in items if i.type is kind]
        if text:
            needle = text.lower()
            items = [
                i for i in items
                if needle in i.title.lower() or needle in (i.key or "").lower() or needle in i.description.lower()
            ]
        now = utcnow()
        return {
            "scope": sprint.name if (scope == "sprint" and sprint) else scope,
            "count": len(items),
            "items": [i.brief(now) for i in items[: max(1, min(limit, 100))]],
            "truncated": len(items) > limit,
        }

    @tool
    @_safe
    async def get_work_item(item_id: str) -> Dict[str, Any]:
        """Full details of one work item by key or id (e.g. 'PROJ-12', '#42', 'SB-7'),
        including its description and refinement-readiness issues."""
        item = await require_item(item_id)
        data = item.brief()
        data.update(
            description=item.description[:2000],
            labels=item.labels,
            parent=item.parent_id,
            sprint_id=item.sprint_id,
            created=item.created_at.isoformat() if item.created_at else None,
            updated=item.updated_at.isoformat() if item.updated_at else None,
            readiness_issues=analytics.item_readiness(item, team) if item.is_open else [],
        )
        return data

    @tool
    @_safe
    async def team_workload() -> Dict[str, Any]:
        """Work in progress per person for the current scope, with the team's WIP limit
        and who is over it or has free capacity."""
        report = await board.report()
        return {
            "wip_limit_per_person": team.wip_limit_per_person,
            "members": [w.model_dump() for w in report.workload],
        }

    @tool
    @_safe
    async def flow_metrics() -> Dict[str, Any]:
        """Flow metrics over the last 30 days (cycle time, lead time, weekly throughput,
        oldest in-progress items) plus sprint velocity history."""
        data = await board.data()
        result = analytics.flow_metrics(data.items)
        result["velocity"] = analytics.velocity(data.items, data.sprints)
        return result

    @tool
    @_safe
    async def backlog_readiness(limit: int = 10) -> Dict[str, Any]:
        """Refinement check of the top of the backlog: which items are ready for planning
        and what the others lack (acceptance criteria, estimate, too large, stale...)."""
        data = await board.data()
        return analytics.backlog_readiness(data.items, data.sprints, team, limit=limit)

    @tool
    @_safe
    async def suggest_sprint_plan(capacity_points: Optional[float] = None) -> Dict[str, Any]:
        """Capacity-based proposal for the next sprint from the prioritised backlog, using
        recent velocity and member availability unless capacity_points is given."""
        data = await board.data()
        return analytics.suggest_sprint_plan(data.items, data.sprints, team, capacity_points)

    @tool
    @_safe
    async def list_sprints() -> Dict[str, Any]:
        """Active, upcoming and recent sprints (or cycles/milestones/iterations)."""
        data = await board.data()
        return {"sprints": [s.model_dump(mode="json") for s in data.sprints]}

    tools: List[BaseTool] = [
        sprint_health,
        list_work_items,
        get_work_item,
        team_workload,
        flow_metrics,
        backlog_readiness,
        suggest_sprint_plan,
        list_sprints,
    ]

    # --- changing the board (guarded) -------------------------------------------

    if guard.can_write and "write" in tracker.capabilities:

        @tool
        @_safe
        async def create_work_item(
            title: str,
            description: str = "",
            item_type: str = "task",
            assignee: str = "",
            points: Optional[float] = None,
            priority: str = "",
            parent_id: str = "",
            add_to_current_sprint: bool = False,
        ) -> Dict[str, Any]:
            """Create a work item on the tracker. Write clear titles and, for stories,
            acceptance criteria in the description."""
            sprint_id = None
            if add_to_current_sprint:
                data = await board.data()
                current = analytics.active_sprint(data.sprints)
                sprint_id = current.id if current else None
            owner = team.tracker_handle(speaker() if assignee.lower() == "me" else assignee, tracker.name) if assignee else None
            draft = WorkItemDraft(
                title=title,
                description=description,
                type=normalize_type(item_type),
                assignee=owner,
                points=points,
                priority=normalize_priority(priority) if priority else None,
                parent_id=parent_id or None,
                sprint_id=sprint_id,
            )
            summary = f"Create {draft.type.value} '{title}'" + (f" for {assignee}" if assignee else "") + (
                " in the current sprint" if sprint_id else ""
            )

            async def run() -> Dict[str, Any]:
                return (await board.create(draft)).brief()

            return await guard.submit(summary, run)

        @tool
        @_safe
        async def update_work_item(
            item_id: str,
            status: str = "",
            assignee: str = "",
            points: Optional[float] = None,
            priority: str = "",
            title: str = "",
        ) -> Dict[str, Any]:
            """Change a work item: status (e.g. 'In Progress', 'Done', 'Blocked'), assignee
            (name, 'me' or 'none' to unassign), estimate points, priority or title."""
            item = await require_item(item_id)
            owner: Optional[str] = None
            if assignee:
                if assignee.lower() in ("none", "unassigned", "nobody"):
                    owner = ""
                else:
                    owner = team.tracker_handle(speaker() if assignee.lower() == "me" else assignee, tracker.name)
            update = WorkItemUpdate(
                status=status or None,
                assignee=owner,
                points=points,
                priority=normalize_priority(priority) if priority else None,
                title=title or None,
            )
            if update.is_empty():
                return {"error": "nothing to change - give a status, assignee, points, priority or title"}
            changes = []
            if status:
                changes.append(f"status {item.status} -> {status}")
            if owner is not None:
                changes.append(f"assignee {item.assignee or 'none'} -> {owner or 'none'}")
            if points is not None:
                changes.append(f"points {item.points if item.points is not None else '-'} -> {points:g}")
            if priority:
                changes.append(f"priority {item.priority.value} -> {update.priority.value}")  # type: ignore[union-attr]
            if title:
                changes.append(f"title -> '{title}'")
            summary = f"Update {item.ref} '{item.title}': " + "; ".join(changes)

            async def run() -> Dict[str, Any]:
                return (await board.update(item.id, update)).brief()

            return await guard.submit(summary, run)

        tools += [create_work_item, update_work_item]

        if "comments" in tracker.capabilities:

            @tool
            @_safe
            async def comment_on_work_item(item_id: str, text: str) -> Dict[str, Any]:
                """Add a comment to a work item (e.g. a blocker note or a decision)."""
                item = await require_item(item_id)

                async def run() -> Dict[str, Any]:
                    await board.comment(item.id, text)
                    return {"commented_on": item.ref}

                return await guard.submit(f"Comment on {item.ref}: \"{text[:120]}\"", run)

            tools.append(comment_on_work_item)

        if "sprint_admin" in tracker.capabilities:

            @tool
            @_safe
            async def start_sprint(name: str, goal: str, item_ids: str = "", length_days: int = 0) -> Dict[str, Any]:
                """Start a new sprint on the built-in board with a Sprint Goal and a comma
                list of item keys to include."""
                refs = [r.strip() for r in item_ids.split(",") if r.strip()]
                days = length_days or team.sprint_length_days

                async def run() -> Dict[str, Any]:
                    sprint = await tracker.start_sprint(name, goal, days, refs)
                    board.invalidate()
                    return sprint.model_dump(mode="json")

                return await guard.submit(
                    f"Start '{name}' ({days} days, goal: {goal}) with {len(refs)} item(s)", run
                )

            @tool
            @_safe
            async def close_sprint() -> Dict[str, Any]:
                """Close the active sprint on the built-in board; unfinished items return to the backlog."""

                async def run() -> Dict[str, Any]:
                    sprint = await tracker.close_sprint()
                    board.invalidate()
                    return sprint.model_dump(mode="json")

                return await guard.submit("Close the active sprint and return unfinished items to the backlog", run)

            tools += [start_sprint, close_sprint]

        if guard.autonomy == "confirm":

            @tool
            @_safe
            async def confirm_action(action_id: str) -> Dict[str, Any]:
                """Execute a previously proposed change. Only call this after a human has
                explicitly confirmed it in a later message."""
                return await guard.confirm(action_id)

            @tool
            @_safe
            async def cancel_action(action_id: str) -> Dict[str, Any]:
                """Discard a proposed change the user declined."""
                return {"cancelled": guard.cancel(action_id)}

            tools += [confirm_action, cancel_action]

    # --- team memory ----------------------------------------------------------------

    @tool
    @_safe
    async def record_standup_update(
        yesterday: str, today: str, blockers: str = "", person: str = "", day: str = ""
    ) -> Dict[str, Any]:
        """Store a standup update (yesterday / today / blockers). person defaults to the
        person talking. Call this whenever someone shares their update, even informally."""
        who = team.canonical_name(person) if person else speaker()
        if not who:
            return {"error": "who is this update from? Ask for their name."}
        ctx = current_context()
        saved = await memory.record_standup(
            who, yesterday, today, blockers, day=_parse_day(day, team.today()), source=ctx.platform
        )
        if has_blocker(blockers):
            saved["hint"] = "A blocker was reported: offer help and consider an action item with an owner."
        return saved

    @tool
    @_safe
    async def get_standup_updates(day: str = "") -> Dict[str, Any]:
        """Standup updates for a day ('' or 'today', 'yesterday', or YYYY-MM-DD), who has not
        checked in yet, and blockers reported in the last 3 days."""
        when = _parse_day(day, team.today())
        updates = await memory.standups(when)
        posted = {u["person"].lower() for u in updates}
        missing = [m.name for m in team.members if m.delivers and m.name.lower() not in posted]
        return {
            "day": when.isoformat(),
            "updates": updates,
            "not_checked_in": missing,
            "recent_blockers": await memory.recent_blockers(),
        }

    @tool
    @_safe
    async def log_decision(title: str, detail: str = "") -> Dict[str, Any]:
        """Record a team decision (what was decided and why) in team memory."""
        return await memory.log_decision(title, detail, made_by=speaker() or "")

    @tool
    @_safe
    async def search_decisions(query: str = "", limit: int = 10) -> Dict[str, Any]:
        """Look up past team decisions, optionally matching words."""
        return {"decisions": await memory.decisions(query, limit)}

    @tool
    @_safe
    async def add_action_item(description: str, owner: str = "", due: str = "") -> Dict[str, Any]:
        """Record an owned follow-up (from a standup, retro, review or conversation).
        due: YYYY-MM-DD (optional)."""
        if due:
            date.fromisoformat(due)
        return await memory.add_action_item(
            description, team.canonical_name(owner) or "", due or None, source=current_context().platform
        )

    @tool
    @_safe
    async def list_action_items(status: str = "open", owner: str = "") -> Dict[str, Any]:
        """List action items: status 'open', 'done' or 'all'; optionally for one owner."""
        return {"action_items": await memory.action_items(status, team.canonical_name(owner) or "")}

    @tool
    @_safe
    async def close_action_item(action_item_id: int) -> Dict[str, Any]:
        """Mark an action item as done."""
        return {"closed": await memory.close_action_item(action_item_id)}

    tools += [
        record_standup_update,
        get_standup_updates,
        log_decision,
        search_decisions,
        add_action_item,
        list_action_items,
        close_action_item,
    ]

    if svc.chat_history is not None:
        history = svc.chat_history

        @tool
        @_safe
        async def search_chat_history(query: str, limit: int = 5) -> Dict[str, Any]:
            """Semantic search over past team conversations across all connected platforms."""
            return {"messages": await history.search(query, k=limit)}

        tools.append(search_chat_history)

    if svc.council is not None:
        council = svc.council

        @tool
        @_safe
        async def deliberate(question: str) -> Dict[str, Any]:
            """Convene the grounded decision council (Delivery, Risk, Product and Team seats
            plus a chair) on a consequential decision, e.g. scope trade-offs, re-planning,
            whether to pull in urgent work. Costs several model calls: use for real decisions only."""
            result = await council.deliberate(question)
            if "error" in result:
                return result
            return {
                "ruling": result["ruling"],
                "seat_positions": {k: v[:400] for k, v in result["seats"].items()},
                "unavailable_seats": result["unavailable_seats"],
            }

        tools.append(deliberate)

    return tools
