"""Situational awareness, rebuilt every turn.

A senior Scrum Master walks into every conversation already knowing what day it
is, how the sprint is going, who they are talking to and what is still open from
last time. The briefing gives the model exactly that, compactly, from cached
board data and team memory. Each section fails soft: a broken tracker never
breaks the conversation.
"""
from __future__ import annotations

import logging
from typing import List

from scrumbot.brain.context import ConversationContext
from scrumbot.brain.guard import ActionGuard
from scrumbot.core.board import Board
from scrumbot.core.render import plain_summary
from scrumbot.memory.store import TeamMemory
from scrumbot.team import TeamProfile

logger = logging.getLogger(__name__)

_PLATFORM_HINTS = {
    "discord": "Discord: keep replies under ~1800 characters.",
    "slack": "Slack: keep it skimmable; Markdown is converted to Slack formatting for you.",
    "telegram": "Telegram: plain, short messages read best on mobile.",
    "teams": "Microsoft Teams: keep it short and skimmable.",
    "cli": "Terminal: plain text with simple bullets.",
    "mcp": "You are being called as a tool by another AI assistant: be complete and factual.",
}


class BriefingBuilder:
    def __init__(self, board: Board, team: TeamProfile, memory: TeamMemory, guard: ActionGuard) -> None:
        self.board = board
        self.team = team
        self.memory = memory
        self.guard = guard

    async def __call__(self, ctx: ConversationContext) -> str:
        team = self.team
        now = team.now()
        lines: List[str] = [
            "## Live situation briefing (refreshed this turn)",
            f"- Now: {now:%A %d %B %Y, %H:%M} ({team.schedule.timezone})",
            f"- Team: {team.name} - {team.methodology}, {team.sprint_length_days}-day sprints, "
            f"WIP limit {team.wip_limit_per_person}/person - tracker: {self.board.tracker.name}",
            f"- Autonomy: {self.guard.describe()}",
        ]

        member = team.resolve_speaker(ctx.platform, ctx.user_id, ctx.user_name)
        who = member.name + (f" ({member.role})" if member and member.role else "") if member else (ctx.user_name or "unknown")
        lines.append(f"- Speaking with: {who} via {ctx.platform} (conversation {ctx.key})")

        try:
            lines.append(f"- Board: {plain_summary(await self.board.report())}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Briefing: board unavailable: %s", exc)
            lines.append(f"- Board: unavailable right now ({exc}). Say so if asked about status.")

        try:
            actions = await self.memory.action_items("open")
            if actions:
                overdue = [a for a in actions if a["overdue"]]
                top = "; ".join(f"#{a['id']} {a['description'][:60]} ({a['owner'] or 'no owner'})" for a in actions[:4])
                lines.append(f"- Open action items: {len(actions)} ({len(overdue)} overdue): {top}")
            updates = await self.memory.standups(team.today())
            active = [m.name for m in team.members if m.capacity > 0]
            if active:
                posted = {u["person"].lower() for u in updates}
                missing = [n for n in active if n.lower() not in posted]
                lines.append(
                    f"- Today's standup: {len(active) - len(missing)}/{len(active)} checked in"
                    + (f"; waiting on {', '.join(missing)}" if missing else "")
                )
            elif updates:
                lines.append(f"- Today's standup: {len(updates)} update(s) posted")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Briefing: memory unavailable: %s", exc)

        if team.members:
            roster = ", ".join(f"{m.name}{' - ' + m.role if m.role else ''}" for m in team.members)
            lines.append(f"- Team members: {roster}")
        if team.working_agreements:
            lines.append("- Working agreements: " + "; ".join(team.working_agreements))
        if team.definition_of_done:
            lines.append("- Definition of Done: " + "; ".join(team.definition_of_done))
        pending = self.guard.pending_for(ctx.key)
        if pending:
            lines.append(
                "- Proposed changes awaiting confirmation here: "
                + "; ".join(f"{a.id}: {a.summary}" for a in pending)
            )
        hint = _PLATFORM_HINTS.get(ctx.platform)
        if hint:
            lines.append(f"- Formatting: {hint}")
        return "\n".join(lines)
