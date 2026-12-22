"""Slack: Events API (mentions + DMs) and the ``/scrum`` slash command.

Setup: create a Slack app, add bot scopes ``app_mentions:read``, ``chat:write``,
``im:history``, ``users:read`` and ``commands``; point Event Subscriptions at
``https://<host>/slack/events`` (events: ``app_mention``, ``message.im``) and a
``/scrum`` slash command at ``https://<host>/slack/commands``. Every request is
verified with the signing secret (with replay protection), acknowledged
immediately, and answered asynchronously.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Dict, Optional
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, HTTPException, Request

from scrumbot.channels.base import IncomingMessage
from scrumbot.channels.notify import LIMITS, chunk_message, to_slack

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

_MENTION = re.compile(r"<@[A-Z0-9]+>")


def verify_signature(secret: str, timestamp: str, body: bytes, signature: str, now: Optional[float] = None) -> bool:
    try:
        if abs((now or time.time()) - int(timestamp)) > 300:
            return False
    except (TypeError, ValueError):
        return False
    base = f"v0:{timestamp}:{body.decode('utf-8')}".encode()
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


class SlackClient:
    def __init__(self, token: str, client: Optional[httpx.AsyncClient] = None) -> None:
        self._client = client or httpx.AsyncClient(
            base_url="https://slack.com/api", headers={"Authorization": f"Bearer {token}"}, timeout=15
        )
        self._names: Dict[str, str] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def post_message(self, channel: str, text: str, thread_ts: Optional[str] = None) -> None:
        for chunk in chunk_message(to_slack(text), LIMITS["slack"]):
            payload: Dict[str, Any] = {"channel": channel, "text": chunk, "unfurl_links": False}
            if thread_ts:
                payload["thread_ts"] = thread_ts
            data = (await self._client.post("/chat.postMessage", json=payload)).json()
            if not data.get("ok"):
                raise RuntimeError(f"Slack chat.postMessage failed: {data.get('error')}")

    async def user_name(self, user_id: str) -> str:
        if user_id not in self._names:
            try:
                data = (await self._client.get("/users.info", params={"user": user_id})).json()
                profile = (data.get("user") or {}).get("profile") or {}
                self._names[user_id] = profile.get("display_name") or profile.get("real_name") or user_id
            except Exception:  # noqa: BLE001
                return user_id
        return self._names[user_id]

    async def respond(self, response_url: str, text: str) -> None:
        await self._client.post(response_url, json={"response_type": "in_channel", "text": to_slack(text)})


def build_slack_router(app: ScrumBotApp, slack: SlackClient) -> APIRouter:
    secret = app.settings.slack_signing_secret or ""
    router = APIRouter(tags=["Slack"])

    async def verified_body(request: Request) -> bytes:
        body = await request.body()
        if not verify_signature(
            secret,
            request.headers.get("X-Slack-Request-Timestamp", ""),
            body,
            request.headers.get("X-Slack-Signature", ""),
        ):
            raise HTTPException(401, "invalid Slack signature")
        return body

    async def answer_event(event: Dict[str, Any]) -> None:
        is_dm = event.get("channel_type") == "im"
        thread = None if is_dm else (event.get("thread_ts") or event.get("ts"))
        msg = IncomingMessage(
            text=_MENTION.sub("", event.get("text", "")).strip(),
            platform="slack",
            channel_id=event["channel"],
            thread_id=thread,
            user_id=event.get("user"),
            user_name=await slack.user_name(event.get("user", "")),
            message_id=event.get("ts"),
            timestamp=event.get("ts"),
        )
        reply = await app.conversation.handle(msg)
        await slack.post_message(event["channel"], reply, thread_ts=thread)

    @router.post("/slack/events")
    async def events(request: Request) -> Dict[str, Any]:
        body = await verified_body(request)
        payload = json.loads(body)
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge")}
        if request.headers.get("X-Slack-Retry-Num"):
            return {"ok": True}  # we already acknowledged the original delivery
        event = payload.get("event") or {}
        relevant = event.get("type") == "app_mention" or (
            event.get("type") == "message" and event.get("channel_type") == "im"
        )
        if relevant and not event.get("bot_id") and not event.get("subtype"):
            await app.queue.enqueue(answer_event, event)
        return {"ok": True}

    async def answer_command(form: Dict[str, str]) -> None:
        msg = IncomingMessage(
            text=form.get("text", ""),
            platform="slack",
            channel_id=form.get("channel_id", "slack"),
            user_id=form.get("user_id"),
            user_name=form.get("user_name"),
        )
        reply = await app.conversation.handle(msg)
        await slack.respond(form["response_url"], reply)

    @router.post("/slack/commands")
    async def commands(request: Request) -> Dict[str, Any]:
        body = await verified_body(request)
        form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        await app.queue.enqueue(answer_command, form)
        return {"response_type": "ephemeral", "text": "On it..."}

    return router
