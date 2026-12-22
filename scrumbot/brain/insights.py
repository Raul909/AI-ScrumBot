"""Proactive insights: speak up when it matters, stay quiet when it doesn't.

The scheduled health check runs the deterministic risk detector and posts only
*new* risks of meaningful severity -- each risk is fingerprinted (kind + items)
and not repeated within 20 hours. A good Scrum Master nudges; a bad bot nags.
"""
from __future__ import annotations

from typing import Optional

from scrumbot.core.analytics import Severity
from scrumbot.core.board import Board
from scrumbot.core.render import render_digest
from scrumbot.memory.store import TeamMemory
from scrumbot.team import TeamProfile


class InsightsEngine:
    def __init__(self, board: Board, memory: TeamMemory, team: TeamProfile) -> None:
        self.board = board
        self.memory = memory
        self.team = team

    async def digest(self, min_severity: Severity = Severity.MEDIUM, force: bool = False) -> Optional[str]:
        """Return a digest of new, significant risks -- or ``None`` if there is nothing to say."""
        report = await self.board.report()
        risks = [r for r in report.risks if r.severity.rank <= min_severity.rank]
        if not force:
            fresh = set(await self.memory.filter_unreported([r.fingerprint for r in risks]))
            risks = [r for r in risks if r.fingerprint in fresh]
        if not risks:
            return None
        await self.memory.mark_reported([r.fingerprint for r in risks])
        return render_digest(report, risks, self.team.name)
