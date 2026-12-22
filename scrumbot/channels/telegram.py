"""Telegram: works out of the box with long polling, or via webhook in production.

* No ``TELEGRAM_WEBHOOK_SECRET``: the bot long-polls ``getUpdates`` -- no public
  URL needed, ideal for trying it on a laptop.
* With a secret: call Telegram's ``setWebhook`` with
  ``url=https://<host>/telegram/webhook`` and ``secret_token=<secret>``; every
  call is verified against it.

In groups the bot only answers commands, @mentions and replies to itself.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
from typing import TYPE_CHECKING, Any, Dict, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request

from scrumbot.channels.base import IncomingMessage
from scrumbot.channels.notify import LIMITS, chunk_message, to_plain

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)


class TelegramClient:
    def __init__(self, token: str, client: Optional[httpx.AsyncClient] = None) -> None:
        self._client = client or httpx.AsyncClient(base_url=f"https://api.telegram.org/bot{token}", timeout=40)
        self.username: Optional[str] = None
        self.bot_id: Optional[int] = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, **params: Any) -> Any:
        data = (await self._client.post(f"/{method}", json=params)).json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description')}")
        return data.get("result")

    async def identify(self) -> None:
        me = await self._call("getMe")
        self.username, self.bot_id = me.get("username"), me.get("id")

    async def send_message(self, chat_id: str, text: str, reply_to: Optional[int] = None) -> None:
        for chunk in chunk_message(to_plain(text), LIMITS["telegram"]):
            params: Dict[str, Any] = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if reply_to:
                params["reply_to_message_id"] = reply_to
            await self._call("sendMessage", **params)

    async def get_updates(self, offset: int, timeout: int = 30) -> list:
        return await self._call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message"])


def _should_answer(message: Dict[str, Any], client: TelegramClient) -> bool:
    if (message.get("chat") or {}).get("type") == "private":
        return True
    text = message.get("text", "")
    if text.startswith("/"):
        return True
    if client.username and f"@{client.username}".lower() in text.lower():
        return True
    replied = (message.get("reply_to_message") or {}).get("from") or {}
    return bool(client.bot_id and replied.get("id") == client.bot_id)


async def handle_update(app: ScrumBotApp, client: TelegramClient, update: Dict[str, Any]) -> None:
    message = update.get("message") or {}
    text = message.get("text") or ""
    sender = message.get("from") or {}
    if not text or sender.get("is_bot") or not _should_answer(message, client):
        return
    if client.username:
        text = text.replace(f"@{client.username}", "").strip()
    chat_id = str(message["chat"]["id"])
    msg = IncomingMessage(
        text=text,
        platform="telegram",
        channel_id=chat_id,
        user_id=str(sender.get("id")),
        user_name=sender.get("username") or " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")])),
        message_id=str(message.get("message_id")),
        timestamp=str(message.get("date")),
    )
    reply = await app.conversation.handle(msg)
    await client.send_message(chat_id, reply, reply_to=message.get("message_id"))


async def run_polling(app: ScrumBotApp, client: TelegramClient) -> None:
    """Long-poll Telegram for updates until cancelled."""
    await client.identify()
    logger.info("Telegram bot @%s polling for messages.", client.username)
    offset = 0
    while True:
        try:
            updates = await client.get_updates(offset)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - network blips: back off and retry
            logger.warning("Telegram polling error: %s", exc)
            await asyncio.sleep(5)
            continue
        for update in updates:
            offset = max(offset, update["update_id"] + 1)
            await app.queue.enqueue(handle_update, app, client, update)


def build_telegram_router(app: ScrumBotApp, client: TelegramClient) -> APIRouter:
    secret = app.settings.telegram_webhook_secret or ""
    router = APIRouter(tags=["Telegram"])

    @router.post("/telegram/webhook")
    async def webhook(request: Request) -> Dict[str, Any]:
        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(supplied, secret):
            raise HTTPException(401, "invalid Telegram secret token")
        if client.username is None:
            try:
                await client.identify()
            except Exception:  # noqa: BLE001
                logger.warning("Telegram getMe failed", exc_info=True)
        await app.queue.enqueue(handle_update, app, client, await request.json())
        return {"ok": True}

    return router
