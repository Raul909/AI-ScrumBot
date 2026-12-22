"""One HTTP gateway for everything inbound.

* ``GET  /health``                         liveness for load balancers / k8s
* ``/v1/*``                                REST API (see channels/api.py), docs at /docs
* ``POST /slack/events``, ``/slack/commands``  Slack
* ``POST /telegram/webhook``               Telegram (webhook mode)
* ``POST /teams/messages``                 Microsoft Teams outgoing webhook
* ``POST /webhooks/tracker``               board events from Jira, GitHub, Linear,
  Azure DevOps or a custom API (``/webhooks/devops`` kept for v3 compatibility)

Tracker webhooks are authenticated by any of: ``X-Webhook-Secret`` header,
GitHub-style ``X-Hub-Signature-256``, Linear-style ``Linear-Signature``, or a
``?secret=`` query parameter. Only meaningful events (status changes, new and
closed items) are announced; the board cache is refreshed on every event.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional

from fastapi import FastAPI, HTTPException, Request

from scrumbot import __version__
from scrumbot.channels.api import build_api_router

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

_GITHUB_ACTIONS = {"opened", "closed", "reopened", "assigned"}


def verify_tracker_webhook(secret: str, body: bytes, headers: Mapping[str, str], query_secret: Optional[str]) -> bool:
    if headers.get("x-webhook-secret") and hmac.compare_digest(headers["x-webhook-secret"], secret):
        return True
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if headers.get("x-hub-signature-256") and hmac.compare_digest(headers["x-hub-signature-256"], f"sha256={digest}"):
        return True
    if headers.get("linear-signature") and hmac.compare_digest(headers["linear-signature"], digest):
        return True
    return bool(query_secret) and hmac.compare_digest(query_secret or "", secret)


def format_tracker_event(payload: Dict[str, Any], headers: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Render a tracker webhook as one chat line, or ``None`` if it is noise."""
    headers = headers or {}

    # Jira
    if "webhookEvent" in payload and isinstance(payload.get("issue"), dict):
        issue = payload["issue"]
        fields = issue.get("fields") or {}
        event = payload["webhookEvent"].split(":")[-1]
        changes = (payload.get("changelog") or {}).get("items") or []
        status_change = next((c for c in changes if c.get("field") == "status"), None)
        if event == "issue_updated" and status_change is None:
            return None
        actor = (payload.get("user") or {}).get("displayName")
        what = (
            f"moved {status_change.get('fromString')} -> **{status_change.get('toString')}**"
            if status_change
            else event.replace("issue_", "").replace("_", " ")
        )
        return f"**{issue.get('key')}** {fields.get('summary', '')} - {what}" + (f" by {actor}" if actor else "")

    # GitHub Issues
    if headers.get("x-github-event") == "issues" or ("issue" in payload and "sender" in payload):
        action = payload.get("action", "")
        if action not in _GITHUB_ACTIONS and not (
            action == "labeled" and (payload.get("label") or {}).get("name", "").lower() in ("blocked", "in progress", "in review")
        ):
            return None
        issue = payload.get("issue") or {}
        detail = action if action != "labeled" else f"marked **{payload['label']['name']}**"
        return f"**#{issue.get('number')}** {issue.get('title', '')} - {detail} by {(payload.get('sender') or {}).get('login', 'someone')}"

    # Linear
    if payload.get("type") == "Issue" and isinstance(payload.get("data"), dict):
        data = payload["data"]
        action = payload.get("action")
        if action == "update" and "stateId" not in (payload.get("updatedFrom") or {}):
            return None
        state = (data.get("state") or {}).get("name", "")
        verb = {"create": "created", "remove": "removed"}.get(action or "", f"moved to **{state}**")
        actor = (payload.get("actor") or {}).get("name")
        return f"**{data.get('identifier')}** {data.get('title', '')} - {verb}" + (f" by {actor}" if actor else "")

    # Azure DevOps service hooks
    if str(payload.get("eventType", "")).startswith("workitem."):
        resource = payload.get("resource") or {}
        fields = resource.get("fields") or (resource.get("revision") or {}).get("fields") or {}
        state = fields.get("System.State")
        if isinstance(state, dict):
            state = state.get("newValue")
        if payload["eventType"] == "workitem.updated" and not isinstance((resource.get("fields") or {}).get("System.State"), dict):
            return None
        title = fields.get("System.Title") or (resource.get("revision") or {}).get("fields", {}).get("System.Title", "")
        item_id = resource.get("workItemId") or resource.get("id")
        return f"**{item_id}** {title} - {payload['eventType'].split('.')[-1]}" + (f" -> **{state}**" if state else "")

    # Generic / custom DevOps API (v3 format)
    event = payload.get("event") or payload.get("type") or "update"
    node = payload.get("node") or payload.get("data") or payload
    title = node.get("title") or node.get("name") or node.get("subject") or node.get("id") or "an item"
    parts = [f"**{event}** - {title}"]
    if status := node.get("status"):
        parts.append(f"status: `{status}`")
    if actor := (payload.get("actor") or node.get("assignee")):
        parts.append(f"by {actor}")
    return " | ".join(parts)


def create_gateway(app: ScrumBotApp, *, slack: Any = None, telegram: Any = None) -> FastAPI:
    s = app.settings
    api = FastAPI(
        title="ScrumBot",
        version=__version__,
        description="AI Scrum Master for any team, tracker and chat platform.",
    )

    @api.get("/health", tags=["Ops"])
    async def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "tracker": app.tracker.name if app.tracker else None,
            "ai": app.agent is not None,
        }

    api.include_router(build_api_router(app))

    async def tracker_webhook(request: Request) -> Dict[str, Any]:
        if not s.webhook_secret:
            raise HTTPException(503, "tracker webhooks disabled: set WEBHOOK_SECRET")
        body = await request.body()
        headers = {k.lower(): v for k, v in request.headers.items()}
        if not verify_tracker_webhook(s.webhook_secret, body, headers, request.query_params.get("secret")):
            raise HTTPException(401, "invalid webhook signature or secret")
        app.board.invalidate()
        payload = await request.json()
        message = format_tracker_event(payload, headers)
        if message and app.team.notify:
            await app.queue.enqueue(app.notifications.broadcast, app.team.notify, message)
        return {"ok": True, "announced": bool(message)}

    api.add_api_route("/webhooks/tracker", tracker_webhook, methods=["POST"], tags=["Tracker webhooks"])
    api.add_api_route("/webhooks/devops", tracker_webhook, methods=["POST"], include_in_schema=False)

    if slack is not None and s.slack_signing_secret:
        from scrumbot.channels.slack import build_slack_router

        api.include_router(build_slack_router(app, slack))
    if telegram is not None and s.telegram_webhook_secret:
        from scrumbot.channels.telegram import build_telegram_router

        api.include_router(build_telegram_router(app, telegram))
    if s.teams_hmac_secret:
        from scrumbot.channels.teams import build_teams_router

        api.include_router(build_teams_router(app))
    return api


async def serve_gateway(app: ScrumBotApp, gateway: FastAPI) -> None:
    import uvicorn

    s = app.settings
    config = uvicorn.Config(gateway, host=s.gateway_host, port=s.gateway_port, log_level="warning", loop="asyncio")
    logger.info("HTTP gateway on http://%s:%d (docs at /docs)", s.gateway_host, s.gateway_port)
    await uvicorn.Server(config).serve()
