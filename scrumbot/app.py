"""Application container and lifecycle.

``ScrumBotApp`` is the composition root: it builds every long-lived resource
once, wires them together and tears them down cleanly. All surfaces (chat
platforms, REST API, MCP server, scheduler) share one started instance -- one
board cache, one memory, one agent, one action guard.

Optional pieces (LLM, chat history, external MCP tools, research tools) fail
soft: the bot still serves deterministic analytics without them.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, List, Optional

from scrumbot.brain.agent import ScrumAgent
from scrumbot.brain.briefing import BriefingBuilder
from scrumbot.brain.guard import ActionGuard
from scrumbot.brain.insights import InsightsEngine
from scrumbot.brain.tools import BrainServices, build_tools
from scrumbot.channels.base import ConversationService
from scrumbot.channels.notify import NotificationHub
from scrumbot.config import Settings, get_settings
from scrumbot.core.board import Board
from scrumbot.memory.db import Database
from scrumbot.memory.store import TeamMemory
from scrumbot.queue import RequestQueue
from scrumbot.team import TeamProfile, load_team_profile
from scrumbot.trackers import Tracker, build_tracker

logger = logging.getLogger(__name__)


def build_checkpointer(settings: Settings) -> Any:
    """MongoDB-backed conversation memory when configured, else in-process."""
    if settings.mongo_db_url:
        try:
            from langgraph.checkpoint.mongodb import MongoDBSaver
            from pymongo import MongoClient

            logger.info("Using MongoDB conversation memory.")
            return MongoDBSaver(MongoClient(settings.mongo_db_url))
        except Exception as exc:  # noqa: BLE001
            logger.warning("MongoDB memory unavailable (%s); using in-process memory.", exc)
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver()


class ScrumBotApp:
    """Owns and wires the application's shared, long-lived resources."""

    def __init__(self, settings: Optional[Settings] = None, team: Optional[TeamProfile] = None) -> None:
        self.settings = settings or get_settings()
        self.team = team or load_team_profile(self.settings.team_config_path)
        self.db: Optional[Database] = None
        self.memory: TeamMemory = None  # type: ignore[assignment]
        self.tracker: Tracker = None  # type: ignore[assignment]
        self.board: Board = None  # type: ignore[assignment]
        self.guard = ActionGuard(self.settings.autonomy)
        self.agent: Optional[ScrumAgent] = None
        self.council: Any = None
        self.chat_history: Any = None
        self.insights: InsightsEngine = None  # type: ignore[assignment]
        self.notifications: NotificationHub = None  # type: ignore[assignment]
        self.conversation = ConversationService(self)
        self.queue = RequestQueue(num_workers=self.settings.queue_workers)
        self.llm_error: Optional[str] = None
        self.external_tools: List[str] = []
        self._mcp_bridge: Any = None
        self._started = False

    async def startup(self, with_agent: bool = True) -> ScrumBotApp:
        """Build resources and start background workers (idempotent)."""
        if self._started:
            return self
        s = self.settings
        self.db = Database(s.database_path)
        self.memory = await TeamMemory(self.db).init()
        self.tracker = await build_tracker(s, self.team, self.db)
        self.board = Board(self.tracker, self.team, ttl_seconds=s.board_cache_seconds)
        self.insights = InsightsEngine(self.board, self.memory, self.team)
        self.notifications = NotificationHub(self.memory, teams_webhook_url=s.teams_webhook_url)
        for legacy in (s.notify_channel_id, s.standup_channel_id):
            target = f"discord:{legacy}" if legacy else None
            if target and target not in self.team.notify:
                self.team.notify.append(target)

        if s.chat_history_enabled:
            try:
                from scrumbot.memory.chat_history import ChatHistory

                self.chat_history = await asyncio.to_thread(ChatHistory, s)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Chat history disabled (%s). Install scrumbot[memory].", exc)

        if with_agent:
            await self._build_agent()

        await self.queue.start()
        self._started = True
        logger.info(
            "ScrumBot ready: team=%s tracker=%s autonomy=%s agent=%s",
            self.team.name, self.tracker.name, s.autonomy, "on" if self.agent else "off",
        )
        return self

    async def _build_agent(self) -> None:
        from scrumbot.llm import get_llm, resolve_model

        s = self.settings
        try:
            llm = get_llm(settings=s)
            fallbacks = [get_llm(m.strip(), s) for m in s.scrum_agent_fallback_models.split(",") if m.strip()]
        except Exception as exc:  # noqa: BLE001
            self.llm_error = str(exc)
            logger.warning("AI conversation disabled: %s", exc)
            return

        if s.council_enabled:
            from scrumbot.brain.council import Council

            self.council = Council(llm, self.board, self.memory, self.team)

        services = BrainServices(
            board=self.board,
            team=self.team,
            memory=self.memory,
            guard=self.guard,
            chat_history=self.chat_history,
            council=self.council,
        )
        tools = build_tools(services)
        if s.research_tools_enabled:
            from scrumbot.integrations.research import get_research_tools

            tools += get_research_tools()

        from scrumbot.integrations.mcp_client import McpBridge

        self._mcp_bridge = McpBridge(s.mcp_servers_config)
        external = await self._mcp_bridge.start()
        self.external_tools = [t.name for t in external]
        tools += external

        async def known_keys() -> List[str]:
            data = await self.board.data()
            return [i.ref for i in data.items]

        async def on_usage(usage: dict) -> None:
            await self.memory.record_usage("agent", usage.get("input_tokens", 0), usage.get("output_tokens", 0))

        async def budget_check() -> Optional[str]:
            if s.llm_daily_token_budget and await self.memory.tokens_today() >= s.llm_daily_token_budget:
                return (
                    "I've used today's AI budget. Instant commands (`health`, `risks`, `actions`, "
                    "`update`) still work, and full answers resume tomorrow."
                )
            return None

        self.agent = ScrumAgent(
            llm,
            tools,
            fallbacks=fallbacks,
            checkpointer=build_checkpointer(s),
            briefing=BriefingBuilder(self.board, self.team, self.memory, self.guard),
            known_keys=known_keys,
            on_usage=on_usage,
            budget_check=budget_check,
            max_history_turns=s.max_history_turns,
            recursion_limit=s.agent_recursion_limit,
        )
        provider, model = resolve_model(settings=s)
        logger.info("Brain: %s:%s with %d tools%s", provider, model, len(tools),
                    f" (+{len(fallbacks)} fallback model(s))" if fallbacks else "")

    async def shutdown(self) -> None:
        """Stop workers and release resources."""
        if not self._started:
            return
        await self.queue.stop()
        if self._mcp_bridge is not None:
            await self._mcp_bridge.aclose()
        if self.notifications is not None:
            await self.notifications.aclose()
        if self.tracker is not None:
            await self.tracker.aclose()
        if self.db is not None:
            await self.db.close()
        self._started = False

    async def __aenter__(self) -> ScrumBotApp:
        return await self.startup()

    async def __aexit__(self, *_exc: object) -> None:
        await self.shutdown()
