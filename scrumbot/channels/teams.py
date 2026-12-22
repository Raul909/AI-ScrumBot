"""Microsoft Teams via an *outgoing webhook* (no Azure Bot registration needed).

Setup: in a team, Manage team -> Apps -> Create an outgoing webhook, callback URL
``https://<host>/teams/messages``; put the security token it shows into
``TEAMS_HMAC_SECRET``. Optionally set ``TEAMS_WEBHOOK_URL`` (an incoming webhook
or Workflows URL for the same channel) so answers that take longer than Teams'
5-second limit, and proactive messages, are posted there.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, Set

from fastapi import APIRouter, HTTPException, Request

from scrumbot.channels.base import IncomingMessage

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

_TAGS = re.compile(r"<[^>]+>")
_AT = re.compile(r"<at>.*?</at>", re.IGNORECASE | re.DOTALL)
SYNC_TIMEOUT = 4.0


def verify_hmac(secret_b64: str, body: bytes, authorization: str) -> bool:
    try:
        key = base64.b64decode(secret_b64)
    except (binascii.Error, ValueError):
        return False
    expected = "HMAC " + base64.b64encode(hmac.new(key, body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, authorization or "")


def clean_text(html_text: str) -> str:
    return re.sub(r"\s+", " ", _TAGS.sub(" ", _AT.sub("", html_text or ""))).replace("&nbsp;", " ").strip()


def build_teams_router(app: ScrumBotApp) -> APIRouter:
    secret = app.settings.teams_hmac_secret or ""
    router = APIRouter(tags=["Microsoft Teams"])
    background: Set[asyncio.Task] = set()

    @router.post("/teams/messages")
    async def messages(request: Request) -> Dict[str, Any]:
        body = await request.body()
        if not verify_hmac(secret, body, request.headers.get("Authorization", "")):
            raise HTTPException(401, "invalid Teams HMAC signature")
        activity = await request.json()
        sender = activity.get("from") or {}
        msg = IncomingMessage(
            text=clean_text(activity.get("text", "")),
            platform="teams",
            channel_id=((activity.get("conversation") or {}).get("id") or "teams").split(";")[0],
            user_id=sender.get("aadObjectId") or sender.get("id"),
            user_name=sender.get("name"),
            message_id=activity.get("id"),
            timestamp=activity.get("timestamp"),
        )
        task = asyncio.create_task(app.conversation.handle(msg))
        try:
            reply = await asyncio.wait_for(asyncio.shield(task), timeout=SYNC_TIMEOUT)
            return {"type": "message", "text": reply}
        except asyncio.TimeoutError:
            if "teams" not in app.notifications.platforms:
                background.add(task)
                task.add_done_callback(background.discard)
                return {
                    "type": "message",
                    "text": "Still thinking. Configure TEAMS_WEBHOOK_URL so I can post longer answers.",
                }

            async def deliver() -> None:
                answer = await task
                await app.notifications.send("teams", f"**{msg.user_name or 'Re'}:** {msg.text[:80]}\n\n{answer}")

            follow = asyncio.create_task(deliver())
            background.add(follow)
            follow.add_done_callback(background.discard)
            return {"type": "message", "text": "Working on it - I'll post the answer here in a moment."}

    return router
