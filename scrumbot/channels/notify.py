"""Outbound messaging for every platform through one hub.

Targets are plain strings, so the team profile can route proactive messages
anywhere: ``slack:C0123``, ``discord:1234``, ``telegram:-100987``, ``teams``
(the configured Teams webhook), or ``webhook:https://...`` -- an incoming
webhook URL for Slack, Discord, Microsoft Teams/Power Automate, Google Chat,
Mattermost, Rocket.Chat or any JSON endpoint (format detected from the URL).

Proactive messages pass outbound hygiene (template residue is blocked, leaked
artefacts stripped) and are de-duplicated per target for 6 hours, persisted in
team memory so restarts don't cause repeats.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from scrumbot.brain.grounding import clean_outbound, has_placeholder
from scrumbot.team import Member

logger = logging.getLogger(__name__)

Sender = Callable[[str, str], Awaitable[None]]  # (channel, text)

LIMITS = {"discord": 1990, "slack": 3900, "telegram": 4000, "teams": 20000, "webhook": 1900}


# --- formatting -----------------------------------------------------------------


def chunk_message(text: str, size: int = 1990) -> List[str]:
    """Split ``text`` into <= ``size`` pieces, preferring line boundaries."""
    text = text or "(no response)"
    if len(text) <= size:
        return [text]
    chunks: List[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > size:
            if current:
                chunks.append(current)
                current = ""
            while len(line) > size:
                chunks.append(line[:size])
                line = line[size:]
        current += line
    if current:
        chunks.append(current)
    return chunks


def to_slack(text: str) -> str:
    """Markdown -> Slack mrkdwn."""
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"<\2|\1>", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    text = re.sub(r"__(.+?)__", r"_\1_", text)
    return re.sub(r"(?m)^#{1,6}\s+(.+)$", r"*\1*", text)


def to_plain(text: str) -> str:
    """Markdown -> readable plain text (Telegram without parse_mode, SMS-like sinks)."""
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"\1", text)
    return text


def mention(member: Member, platform: str) -> str:
    handle = member.handles.get(platform)
    if not handle:
        return member.name
    if platform in ("slack", "discord"):
        return f"<@{handle}>"
    if platform == "telegram":
        return f"@{handle.lstrip('@')}"
    return member.name


def webhook_payload(url: str, text: str) -> Tuple[dict, str]:
    """Build the right JSON body for an incoming-webhook URL; returns (payload, kind)."""
    host = urlparse(url).netloc.lower()
    if "hooks.slack.com" in host:
        return {"text": to_slack(text)}, "slack"
    if "discord.com" in host or "discordapp.com" in host:
        return {"content": text[: LIMITS["discord"]]}, "discord"
    if "chat.googleapis.com" in host:
        return {"text": text}, "google_chat"
    if "office.com" in host or "logic.azure.com" in host or "powerautomate" in host or "powerplatform" in host:
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
            "body": [{"type": "TextBlock", "text": text, "wrap": True}],
        }
        return {
            "type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}],
        }, "teams"
    # Mattermost, Rocket.Chat and most generic receivers accept {"text": ...}.
    return {"text": text, "content": text}, "generic"


# --- hub ----------------------------------------------------------------------------


def parse_target(target: str) -> Tuple[str, str]:
    target = target.strip()
    if target.startswith(("http://", "https://")):
        return "webhook", target
    platform, _, channel = target.partition(":")
    return platform.lower(), channel


class NotificationHub:
    def __init__(self, memory=None, teams_webhook_url: Optional[str] = None, client: Optional[httpx.AsyncClient] = None) -> None:
        self._memory = memory
        self._senders: Dict[str, Sender] = {}
        self._teams_url = teams_webhook_url
        self._client = client or httpx.AsyncClient(timeout=15)
        self.register("webhook", self._send_webhook)
        if teams_webhook_url:
            self.register("teams", lambda _channel, text: self._send_webhook(teams_webhook_url, text))

    @property
    def platforms(self) -> List[str]:
        return sorted(self._senders)

    def register(self, platform: str, sender: Sender) -> None:
        self._senders[platform.lower()] = sender

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _send_webhook(self, url: str, text: str) -> None:
        payload, kind = webhook_payload(url, text)
        size = LIMITS["discord"] if kind == "discord" else 15000
        for chunk in chunk_message(text, size):
            body = payload if len(chunk) == len(text) else webhook_payload(url, chunk)[0]
            response = await self._client.post(url, json=body)
            response.raise_for_status()

    async def send(self, target: str, text: str) -> bool:
        """Deliver ``text`` to one target. Returns False if no route exists or delivery failed."""
        platform, channel = parse_target(target)
        sender = self._senders.get(platform)
        if sender is None:
            logger.warning("No sender registered for '%s' (target %s).", platform, target)
            return False
        try:
            await sender(channel, text)
            return True
        except Exception:  # noqa: BLE001 - one bad target must not stop the others
            logger.exception("Delivery to %s failed", target)
            return False

    @staticmethod
    def _fingerprint(target: str, text: str) -> str:
        normalised = re.sub(r"\d+", "#", re.sub(r"\s+", " ", text.lower())).strip()
        return "out:" + hashlib.sha256(f"{target}|{normalised}".encode()).hexdigest()[:32]

    async def broadcast(self, targets: Iterable[str], text: str, *, dedupe: bool = True) -> int:
        """Send a proactive message to many targets with hygiene and dedupe. Returns deliveries."""
        text = clean_outbound(text)
        if not text:
            return 0
        if has_placeholder(text):
            logger.error("Blocked a proactive message containing template placeholders.")
            return 0
        delivered = 0
        for target in targets:
            fp = self._fingerprint(target, text)
            if dedupe and self._memory is not None and not await self._memory.filter_unreported([fp], within_hours=6):
                logger.info("Skipped duplicate message to %s", target)
                continue
            if await self.send(target, text):
                delivered += 1
                if self._memory is not None:
                    await self._memory.mark_reported([fp])
        return delivered
