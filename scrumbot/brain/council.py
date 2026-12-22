"""Grounded council: structured deliberation for consequential decisions.

For questions like "should we pull the refunds epic into this sprint?" a single
answer is not enough. The council gives four perspectives the same FACTS pack
(live sprint report, matching work items, open action items, past decisions),
asks each for a position *with evidence from the pack*, then a chair at low
temperature deletes unsupported claims and rules -- naming one owner and next
step, and listing what is still unknown.

It is always grounded, whichever model provider is configured, and a failed seat
is reported rather than silently dropped.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List

from langchain_core.messages import HumanMessage, SystemMessage

from scrumbot.core.board import Board
from scrumbot.core.render import plain_summary
from scrumbot.memory.store import TeamMemory
from scrumbot.team import TeamProfile

logger = logging.getLogger(__name__)

SEATS: Dict[str, str] = {
    "Delivery": "You optimise for finishing the Sprint Goal predictably: flow, WIP, sequencing, dependencies.",
    "Risk": "You hunt for what could go wrong: hidden blockers, untested assumptions, quality, security, dates.",
    "Product": "You represent customer value and the Product Owner: outcomes, priorities, what to cut.",
    "Team": "You protect sustainable pace and collaboration: load, focus, hand-offs, learning.",
}

_SEAT_RULES = """\
You are the {seat} seat on a Scrum team's decision council. {lens}
Use ONLY the FACTS below. If the facts don't cover something, say "unknown" - never invent.
Answer in at most 120 words, exactly in this shape:
Position: <your recommendation>
Evidence: <quote or cite specific facts: item keys, numbers>
Risk: <the main risk of your position>
Next step: <one owner + one action>

FACTS
{facts}"""

_CHAIR_RULES = """\
You chair a Scrum team's decision council. Read the seats' positions and the FACTS.
1. Delete any claim not supported by the FACTS.
2. Where seats disagree, rule on the disagreement and say why.
3. Be decisive but honest about uncertainty.
Reply in at most 170 words, exactly in this shape:
Decision: <one sentence>
Why: <2-3 bullets grounded in the facts>
Dissent: <the strongest counter-view worth remembering, or "none">
Next step: <owner> - <action> - <when>
Unknowns: <what would change the decision, or "none">

FACTS
{facts}"""

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,}")


def _text(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


class Council:
    def __init__(self, llm: Any, board: Board, memory: TeamMemory, team: TeamProfile, seats: Dict[str, str] = SEATS) -> None:
        self.llm = llm
        self.board = board
        self.memory = memory
        self.team = team
        self.seats = seats

    async def facts(self, question: str) -> str:
        lines: List[str] = [f"Team: {self.team.name}. Today: {self.team.today().isoformat()}."]
        try:
            report = await self.board.report()
            lines.append("Sprint: " + plain_summary(report))
            for risk in report.risks[:6]:
                lines.append(f"Risk [{risk.severity.value}] {risk.title}: {risk.detail}")
            load = ", ".join(f"{m.name} {m.active} active/{m.open_items} open" for m in report.workload if m.open_items)
            if load:
                lines.append(f"Workload: {load} (WIP limit {self.team.wip_limit_per_person})")
            words = {w.lower() for w in _WORD.findall(question)}
            data = await self.board.data()
            related = [
                i for i in data.items
                if (i.key or "").lower() in words or len(words & {w.lower() for w in _WORD.findall(i.title)}) >= 1
            ][:8]
            for item in related:
                b = item.brief()
                lines.append(
                    f"Item {b['key']}: {b['title']} | {b['status']} | {b['assignee']}"
                    + (f" | {b['points']:g} pts" if "points" in b else "")
                    + (f" | priority {b['priority']}" if "priority" in b else "")
                )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Board: UNAVAILABLE ({exc}) - treat all board facts as unknown.")
        try:
            for a in (await self.memory.action_items("open"))[:5]:
                lines.append(f"Open action #{a['id']}: {a['description']} (owner {a['owner'] or 'none'})")
            for d in await self.memory.decisions(limit=3):
                lines.append(f"Past decision: {d['title']} - {d['detail'][:120]}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Team memory: UNAVAILABLE ({exc}).")
        return "\n".join(lines)

    async def deliberate(self, question: str) -> Dict[str, Any]:
        facts = await self.facts(question)

        async def seat(name: str, lens: str) -> str:
            reply = await self.llm.ainvoke(
                [SystemMessage(content=_SEAT_RULES.format(seat=name, lens=lens, facts=facts)), HumanMessage(content=question)]
            )
            return _text(reply).strip()

        results = await asyncio.gather(*(seat(name, lens) for name, lens in self.seats.items()), return_exceptions=True)
        positions: Dict[str, str] = {}
        failed: List[str] = []
        for name, result in zip(self.seats, results, strict=True):
            if isinstance(result, Exception):
                logger.warning("Council seat %s failed: %s", name, result)
                failed.append(name)
            else:
                positions[name] = result
        if not positions:
            return {"error": "the council could not convene (all model calls failed)"}

        transcript = "\n\n".join(f"### {name}\n{text}" for name, text in positions.items())
        if failed:
            transcript += f"\n\n(Seats unavailable: {', '.join(failed)})"
        ruling = await self.llm.ainvoke(
            [SystemMessage(content=_CHAIR_RULES.format(facts=facts)), HumanMessage(content=f"Question: {question}\n\n{transcript}")]
        )
        return {"question": question, "ruling": _text(ruling).strip(), "seats": positions, "unavailable_seats": failed}
