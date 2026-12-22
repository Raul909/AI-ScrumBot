"""Platform-agnostic ceremony scheduler.

Ticks every 30 seconds and runs each job when it is due in the team's timezone:

* daily jobs (``"09:30"``) on the team's workdays, weekly jobs (``"fri@15:30"``)
  on their weekday;
* a 90-minute catch-up window, so a restart at 09:40 still sends the 09:30
  standup prompt;
* runs are persisted in team memory, so a restart never replays a job.

Messages go to the team profile's ``notify`` targets through the notification
hub, so the same schedule drives Slack, Discord, Teams, Telegram or webhooks.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Awaitable, Callable, Dict, List, Optional, Tuple

from scrumbot.brain.prompts import STANDUP_PROMPT
from scrumbot.channels.base import IncomingMessage
from scrumbot.channels.notify import mention, parse_target
from scrumbot.core.analytics import select_scope

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
GRACE = timedelta(minutes=90)
Slot = Tuple[Optional[int], time]


def parse_slot(value: str) -> Slot:
    """``"09:30"`` -> (None, 09:30); ``"fri@16:30"`` -> (4, 16:30)."""
    day: Optional[int] = None
    text = value.strip().lower()
    if "@" in text:
        day_text, _, text = text.partition("@")
        day = _DAYS.index(day_text.strip()[:3])
    hour, _, minute = text.partition(":")
    return day, time(int(hour), int(minute or 0))


def is_due(now: datetime, slot: Slot, workdays: set, grace: timedelta = GRACE) -> bool:
    """True if ``now`` (team-local) is within the catch-up window of ``slot`` today."""
    weekday, at = slot
    if weekday is None and now.weekday() not in workdays:
        return False
    if weekday is not None and now.weekday() != weekday:
        return False
    scheduled = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    return scheduled <= now <= scheduled + grace


class Scheduler:
    def __init__(self, app: ScrumBotApp, tick_seconds: float = 30) -> None:
        self.app = app
        self.tick_seconds = tick_seconds

    @property
    def targets(self) -> List[str]:
        return self.app.team.notify

    def jobs(self) -> Dict[str, Tuple[Slot, Callable[[], Awaitable[Optional[str]]]]]:
        schedule = self.app.team.schedule
        table = {
            "standup_prompt": (schedule.standup_prompt, self.standup_prompt),
            "standup_followup": (schedule.standup_followup, self.standup_followup),
            "standup_digest": (schedule.standup_digest, self.standup_digest),
            "health_check": (schedule.health_check, self.health_check),
            "planning_prep": (schedule.planning_prep, lambda: self.ceremony("plan", "Sprint planning prep")),
            "review_prep": (schedule.review_prep, lambda: self.ceremony("review", "Sprint review prep")),
            "retro_prep": (schedule.retro_prep, lambda: self.ceremony("retro", "Retrospective prep")),
        }
        jobs = {}
        for name, (value, fn) in table.items():
            if not value:
                continue
            try:
                jobs[name] = (parse_slot(value), fn)
            except (ValueError, IndexError):
                logger.error("Invalid schedule for %s: %r", name, value)
        return jobs

    # --- jobs -----------------------------------------------------------------------

    async def standup_prompt(self) -> Optional[str]:
        return STANDUP_PROMPT.format(team=self.app.team.name)

    async def standup_followup(self) -> Optional[str]:
        """Return None; this job sends per-platform messages itself (mentions differ)."""
        app = self.app
        posted = {u["person"].lower() for u in await app.memory.standups(app.team.today())}
        missing = [m for m in app.team.members if m.delivers and m.name.lower() not in posted]
        if not missing:
            return None
        in_flight: Dict[str, List[str]] = {}
        try:
            data = await app.board.data()
            _, scope = select_scope(data.items, data.sprints)
            for item in scope:
                if item.state.is_active and item.assignee:
                    name = app.team.canonical_name(item.assignee) or item.assignee
                    in_flight.setdefault(name.lower(), []).append(item.ref)
        except Exception:  # noqa: BLE001 - the nudge still works without board data
            logger.warning("Follow-up without board data", exc_info=True)
        for target in self.targets:
            platform, _ = parse_target(target)
            lines = ["Quick nudge - still waiting on standup updates from:"]
            for member in missing:
                items = in_flight.get(member.name.lower())
                lines.append(f"- {mention(member, platform)}" + (f" (in flight: {', '.join(items[:4])})" if items else ""))
            lines.append("Reply with `update yesterday: ... today: ... blockers: ...` - takes 30 seconds.")
            await app.notifications.broadcast([target], "\n".join(lines))
        return None

    async def standup_digest(self) -> Optional[str]:
        msg = IncomingMessage(text="", platform="scheduler", channel_id="standup_digest", command="standup")
        return await self.app.conversation.handle(msg)

    async def health_check(self) -> Optional[str]:
        return await self.app.insights.digest()

    async def ceremony(self, command: str, title: str) -> Optional[str]:
        msg = IncomingMessage(text="", platform="scheduler", channel_id=f"{command}_prep", command=command)
        if self.app.agent is None:
            return f"**{title}** is coming up. Current state:\n\n" + await self.app.conversation.run_command("health", "", msg)
        return f"**{title}**\n\n" + await self.app.conversation.handle(msg)

    # --- engine -----------------------------------------------------------------------

    async def tick(self, now: Optional[datetime] = None) -> List[str]:
        """Run every job that is due and has not run today. Returns the jobs run."""
        team = self.app.team
        now = now or team.now()
        workdays = team.schedule.workday_numbers
        ran: List[str] = []
        for name, (slot, fn) in self.jobs().items():
            if not is_due(now, slot, workdays):
                continue
            if await self.app.memory.has_run(name, now.date()):
                continue
            await self.app.memory.mark_run(name, now.date())  # mark first: never double-post
            ran.append(name)
            try:
                text = await fn()
                if text:
                    await self.app.notifications.broadcast(self.targets, text, dedupe=False)
                logger.info("Scheduled job %s done.", name)
            except Exception:  # noqa: BLE001 - one failing job must not stop the others
                logger.exception("Scheduled job %s failed", name)
        return ran

    async def run_forever(self) -> None:
        if not self.targets:
            logger.info("Scheduler idle: no `notify` targets in the team profile.")
        else:
            logger.info("Scheduler running for %s -> %s", ", ".join(self.jobs()), ", ".join(self.targets))
        while True:
            if self.targets:
                try:
                    await self.tick()
                except Exception:  # noqa: BLE001
                    logger.exception("Scheduler tick failed")
            await asyncio.sleep(self.tick_seconds)
