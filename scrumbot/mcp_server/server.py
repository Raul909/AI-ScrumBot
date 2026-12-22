"""ScrumBot as an MCP server (``pip install 'scrumbot[mcp]'``).

Any MCP client -- Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, your
own agents -- gets the Scrum Master's brain and the team's live sprint data as
tools, plus the ceremony playbooks as prompts. Runs over stdio (local clients)
or HTTP/SSE (shared, alongside the bot).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from scrumbot.app import ScrumBotApp
from scrumbot.brain.prompts import CEREMONIES
from scrumbot.channels.base import COMMANDS, IncomingMessage
from scrumbot.config import get_settings
from scrumbot.core import analytics
from scrumbot.core.render import render_report

logger = logging.getLogger(__name__)


def create_mcp_server(app: ScrumBotApp) -> Any:
    from fastmcp import FastMCP

    mcp = FastMCP(
        "ScrumBot",
        instructions=(
            "ScrumBot is the team's AI Scrum Master. Use sprint_health / list_risks for status, "
            "ask_scrum_master for judgement and coaching, run_ceremony for standups, planning, "
            "refinement, reviews and retros."
        ),
    )

    def _msg(text: str, conversation_id: str, user: Optional[str] = None, command: Optional[str] = None) -> IncomingMessage:
        return IncomingMessage(text=text, platform="mcp", channel_id=conversation_id, user_name=user, user_id=user, command=command)

    @mcp.tool
    async def ask_scrum_master(question: str, conversation_id: str = "mcp", user: Optional[str] = None) -> str:
        """Ask the AI Scrum Master anything about the team's work, process or a decision."""
        return await app.conversation.handle(_msg(question, conversation_id, user))

    @mcp.tool
    async def run_ceremony(name: str, details: str = "", conversation_id: str = "mcp") -> str:
        """Run a ceremony or command: standup, plan, refine, review, retro, board, workload, flow, health, risks, actions, decide."""
        if name not in COMMANDS:
            return f"Unknown ceremony '{name}'. Available: {', '.join(sorted(COMMANDS))}"
        return await app.conversation.handle(_msg(details, conversation_id, command=name))

    @mcp.tool
    async def sprint_health(markdown: bool = False) -> Any:
        """Live sprint health: progress vs time, health score, risks, workload (no AI call)."""
        report = await app.board.report()
        return render_report(report, app.team.name) if markdown else report.model_dump(mode="json")

    @mcp.tool
    async def list_risks() -> Dict[str, Any]:
        """Risks detected on the board, with evidence and suggested actions."""
        report = await app.board.report()
        return {"health_score": report.health_score, "risks": [r.model_dump(mode="json") for r in report.risks]}

    @mcp.tool
    async def team_workload() -> Dict[str, Any]:
        """Work in progress per person and WIP-limit breaches."""
        report = await app.board.report()
        return {"wip_limit_per_person": app.team.wip_limit_per_person, "members": [m.model_dump() for m in report.workload]}

    @mcp.tool
    async def list_work_items(state: str = "", assignee: str = "", text: str = "", limit: int = 30) -> Dict[str, Any]:
        """Work items in the current sprint (or current work), filterable by state, assignee, text."""
        data = await app.board.data()
        _, items = analytics.select_scope(data.items, data.sprints)
        if state:
            items = [i for i in items if i.state.value == state or i.status.lower() == state.lower()]
        if assignee:
            items = [i for i in items if i.assignee and assignee.lower() in i.assignee.lower()]
        if text:
            items = [i for i in items if text.lower() in i.title.lower() or text.lower() in (i.key or "").lower()]
        return {"count": len(items), "items": [i.brief() for i in items[:limit]]}

    @mcp.tool
    async def flow_metrics() -> Dict[str, Any]:
        """Cycle time, lead time, throughput, ageing WIP and velocity."""
        data = await app.board.data()
        return {**analytics.flow_metrics(data.items), "velocity": analytics.velocity(data.items, data.sprints)}

    @mcp.tool
    async def backlog_readiness(limit: int = 15) -> Dict[str, Any]:
        """Which top backlog items are ready for planning and what the rest need."""
        data = await app.board.data()
        return analytics.backlog_readiness(data.items, data.sprints, app.team, limit=limit)

    @mcp.tool
    async def record_standup_update(person: str, yesterday: str, today: str, blockers: str = "") -> Dict[str, Any]:
        """Record a team member's standup update."""
        return await app.memory.record_standup(
            app.team.canonical_name(person) or person, yesterday, today, blockers, day=app.team.today(), source="mcp"
        )

    @mcp.tool
    async def get_standup_updates(day: str = "") -> Dict[str, Any]:
        """Standup updates for a day (YYYY-MM-DD, default today)."""
        from datetime import date

        when = date.fromisoformat(day) if day else app.team.today()
        return {"day": when.isoformat(), "updates": await app.memory.standups(when)}

    @mcp.tool
    async def list_action_items(status: str = "open") -> Dict[str, Any]:
        """Team action items: open, done or all."""
        return {"action_items": await app.memory.action_items(status)}

    if app.chat_history is not None:

        @mcp.tool
        async def search_chat_history(query: str, limit: int = 5) -> Any:
            """Semantic search over the team's past conversations."""
            return await app.chat_history.search(query, k=limit)

    def _ceremony_prompt(name: str, instruction: str) -> None:
        @mcp.prompt(name=f"scrum_{name}", description=f"ScrumBot playbook: {name}")
        def prompt(details: str = "") -> str:
            text = f"Act as the team's senior Scrum Master using the ScrumBot tools.\n\n{instruction}"
            return text + (f"\n\nContext: {details}" if details else "")

    for name, instruction in CEREMONIES.items():
        _ceremony_prompt(name, instruction)

    return mcp


async def serve(app: ScrumBotApp, transport: str, host: str, port: int) -> None:
    """Run the MCP server against an already-started ``app``."""
    mcp = create_mcp_server(app)
    kwargs: Dict[str, Any] = {"host": host, "port": port} if transport in ("http", "sse") else {}
    logger.info("MCP server starting (transport=%s)", transport)
    await mcp.run_async(transport=transport, show_banner=False, **kwargs)


def run(transport: Optional[str] = None) -> None:
    """Standalone entry point (``python -m scrumbot.mcp_server``)."""
    settings = get_settings()

    async def _main() -> None:
        async with ScrumBotApp(settings) as app:
            await serve(app, transport or settings.mcp_transport, settings.mcp_host, settings.mcp_port)

    asyncio.run(_main())
