"""REST API: integrate ScrumBot with anything that can make an HTTP call.

Zapier, n8n, Make, Power Automate, internal portals, CI pipelines, other bots.
All ``/v1`` routes need ``Authorization: Bearer $API_TOKEN``; with no token
configured they are disabled (secure by default). Interactive docs: ``/docs``.
"""
from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from scrumbot import __version__
from scrumbot.channels.base import COMMANDS, IncomingMessage
from scrumbot.core import analytics
from scrumbot.core.render import render_report

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp


class ChatRequest(BaseModel):
    message: str = Field(..., examples=["What's blocking the sprint?"])
    conversation_id: str = Field("default", description="Keeps memory per conversation.")
    user: Optional[str] = Field(None, description="Who is asking (name or handle).")
    platform: str = Field("api", description="Calling app, e.g. 'zapier', 'portal'.")


class CommandRequest(BaseModel):
    args: str = ""
    conversation_id: str = "default"
    user: Optional[str] = None


class StandupUpdate(BaseModel):
    person: str
    yesterday: str = ""
    today: str = ""
    blockers: str = ""


class ActionItemIn(BaseModel):
    description: str
    owner: str = ""
    due: Optional[str] = None


def build_api_router(app: ScrumBotApp) -> APIRouter:
    token = app.settings.api_token

    async def authorize(authorization: Optional[str] = Header(default=None)) -> None:
        if not token:
            raise HTTPException(503, "REST API disabled: set API_TOKEN to enable it.")
        supplied = (authorization or "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(supplied, token):
            raise HTTPException(401, "invalid or missing bearer token")

    router = APIRouter(prefix="/v1", dependencies=[Depends(authorize)], tags=["ScrumBot API"])

    @router.get("/info")
    async def info() -> Dict[str, Any]:
        return {
            "version": __version__,
            "team": app.team.name,
            "tracker": app.tracker.name,
            "autonomy": app.settings.autonomy,
            "ai_enabled": app.agent is not None,
            "commands": sorted(COMMANDS),
            "notification_platforms": app.notifications.platforms,
            "external_tools": app.external_tools,
        }

    @router.post("/chat")
    async def chat(body: ChatRequest) -> Dict[str, Any]:
        msg = IncomingMessage(
            text=body.message, platform=body.platform, channel_id=body.conversation_id,
            user_name=body.user, user_id=body.user,
        )
        return {"reply": await app.conversation.handle(msg), "conversation_id": body.conversation_id}

    @router.post("/commands/{name}")
    async def command(name: str, body: CommandRequest) -> Dict[str, Any]:
        if name not in COMMANDS:
            raise HTTPException(404, f"unknown command; available: {', '.join(sorted(COMMANDS))}")
        msg = IncomingMessage(
            text=body.args, platform="api", channel_id=body.conversation_id,
            user_name=body.user, user_id=body.user, command=name,
        )
        return {"reply": await app.conversation.handle(msg)}

    @router.get("/sprint/health")
    async def sprint_health(format: str = Query("json", pattern="^(json|markdown)$")) -> Any:
        report = await app.board.report()
        if format == "markdown":
            return {"markdown": render_report(report, app.team.name)}
        return report.model_dump(mode="json")

    @router.get("/risks")
    async def risks() -> Dict[str, Any]:
        report = await app.board.report()
        return {"health_score": report.health_score, "risks": [r.model_dump(mode="json") for r in report.risks]}

    @router.get("/workload")
    async def workload() -> Dict[str, Any]:
        report = await app.board.report()
        return {"wip_limit_per_person": app.team.wip_limit_per_person, "members": [m.model_dump() for m in report.workload]}

    @router.get("/flow")
    async def flow() -> Dict[str, Any]:
        data = await app.board.data()
        return {**analytics.flow_metrics(data.items), "velocity": analytics.velocity(data.items, data.sprints)}

    @router.get("/backlog/readiness")
    async def readiness(limit: int = 15) -> Dict[str, Any]:
        data = await app.board.data()
        return analytics.backlog_readiness(data.items, data.sprints, app.team, limit=limit)

    @router.get("/standups")
    async def standups(day: Optional[str] = None) -> Dict[str, Any]:
        from datetime import date

        when = date.fromisoformat(day) if day else app.team.today()
        return {"day": when.isoformat(), "updates": await app.memory.standups(when)}

    @router.post("/standups")
    async def post_standup(body: StandupUpdate) -> Dict[str, Any]:
        person = app.team.canonical_name(body.person) or body.person
        return await app.memory.record_standup(
            person, body.yesterday, body.today, body.blockers, day=app.team.today(), source="api"
        )

    @router.get("/action-items")
    async def action_items(status: str = "open") -> Dict[str, Any]:
        return {"action_items": await app.memory.action_items(status)}

    @router.post("/action-items")
    async def add_action_item(body: ActionItemIn) -> Dict[str, Any]:
        return await app.memory.add_action_item(body.description, body.owner, body.due, source="api")

    @router.get("/usage")
    async def usage(days: int = 7) -> Dict[str, Any]:
        return {"llm_usage": await app.memory.usage(days)}

    return router
