"""Platform-neutral conversation handling.

Every chat surface (Discord, Slack, Teams, Telegram, REST, CLI, MCP) turns its
native event into an :class:`IncomingMessage` and calls
:meth:`ConversationService.handle`. That is the whole integration contract, so
adding a platform means writing only the transport, never the behaviour.

Deterministic commands (``health``, ``risks``, ``actions``, ``update``, ``help``)
answer instantly without an LLM; ceremonies and free conversation go to the
agent; ``decide`` convenes the grounded council.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Optional, Tuple

from scrumbot.brain.context import ConversationContext
from scrumbot.brain.prompts import CEREMONIES, HELP_TEXT
from scrumbot.core.render import render_report, render_risk, render_standups
from scrumbot.http import IntegrationError
from scrumbot.memory.store import has_blocker

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

DETERMINISTIC = {"help", "health", "risks", "actions", "update"}
AGENT_COMMANDS = set(CEREMONIES) | {"decide"}
COMMANDS = DETERMINISTIC | AGENT_COMMANDS
ALIASES = {"planning": "plan", "refinement": "refine", "retrospective": "retro", "status": "health", "decision": "decide", "start": "help"}

_LABELS = {
    "yesterday": "yesterday", "done": "yesterday", "did": "yesterday", "completed": "yesterday",
    "today": "today", "doing": "today", "next": "today", "plan": "today",
    "blocker": "blockers", "blockers": "blockers", "blocked": "blockers",
    "impediment": "blockers", "impediments": "blockers",
}
_LABEL_RE = re.compile(r"(?i)\b(" + "|".join(sorted(_LABELS, key=len, reverse=True)) + r")\s*[:\-\u2013]")


@dataclass
class IncomingMessage:
    text: str
    platform: str = "api"
    channel_id: str = "default"
    thread_id: Optional[str] = None
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    message_id: Optional[str] = None
    timestamp: Optional[str] = None
    command: Optional[str] = None  # set by platforms with native slash commands

    def context(self) -> ConversationContext:
        return ConversationContext(
            platform=self.platform,
            channel_id=self.channel_id,
            thread_id=self.thread_id,
            user_id=self.user_id,
            user_name=self.user_name,
        )


def parse_standup(text: str) -> Optional[Dict[str, str]]:
    """Parse 'yesterday: ... today: ... blockers: ...' (any order/separators)."""
    matches = list(_LABEL_RE.finditer(text or ""))
    if not matches:
        return None
    fields = {"yesterday": "", "today": "", "blockers": ""}
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        value = text[match.end():end].strip().strip(";,").strip()
        key = _LABELS[match.group(1).lower()]
        fields[key] = (fields[key] + " " + value).strip() if fields[key] else value
    if not (fields["yesterday"] or fields["today"]):
        return None
    return fields


def parse_command(text: str) -> Tuple[Optional[str], str]:
    """Return ``(command, args)`` or ``(None, text)`` for free conversation."""
    stripped = (text or "").strip()
    if not stripped:
        return None, ""
    first, _, rest = stripped.partition(" ") if " " in stripped else (stripped, "", "")
    if "\n" in first:
        first, _, tail = first.partition("\n")
        rest = (tail + " " + rest).strip()
    explicit = first[:1] in ("/", "!")
    token = first.lstrip("/!").split("@")[0].lower().rstrip(":,")
    token = ALIASES.get(token, token)
    if token not in COMMANDS:
        return None, stripped
    rest = rest.strip()
    if explicit or not rest:
        return token, rest
    if token == "update" and parse_standup(rest):
        return token, rest
    return None, stripped


def friendly_error(exc: Exception, tracker: str = "tracker") -> str:
    if isinstance(exc, IntegrationError):
        return f"I couldn't reach the {tracker} board: {exc}. The data may be stale; try again shortly."
    name = exc.__class__.__name__
    if any(word in name for word in ("RateLimit", "Authentication", "APIConnection", "APIStatus", "Timeout")):
        return (
            f"My AI model is unavailable right now ({name}). Instant commands like `health`, "
            "`risks` and `actions` still work."
        )
    return f"Something went wrong while handling that ({name}). The team admin can check the logs."


class ConversationService:
    def __init__(self, app: ScrumBotApp) -> None:
        self.app = app

    # --- helpers --------------------------------------------------------------

    def _speaker(self, msg: IncomingMessage) -> Optional[str]:
        member = self.app.team.resolve_speaker(msg.platform, msg.user_id, msg.user_name)
        return member.name if member else (msg.user_name or msg.user_id)

    async def remember(self, msg: IncomingMessage) -> None:
        """Store a message in semantic chat history (if enabled)."""
        history = self.app.chat_history
        if history is None or not msg.message_id or not msg.text.strip():
            return
        try:
            await history.save(
                message_id=msg.message_id,
                platform=msg.platform,
                channel=msg.channel_id,
                author=self._speaker(msg) or "unknown",
                content=msg.text,
                timestamp=msg.timestamp or "",
            )
        except Exception:  # noqa: BLE001 - recall is best-effort
            logger.debug("Could not store message", exc_info=True)

    async def _ask(self, text: str, msg: IncomingMessage) -> str:
        agent = self.app.agent
        if agent is None:
            return (
                "AI conversation is not configured (set an LLM key such as ANTHROPIC_API_KEY or "
                "OPENAI_API_KEY). Instant commands work now: `health`, `risks`, `standup`, `update`, `actions`, `help`."
            )
        return await agent.ask(text, msg.context())

    # --- entry points -----------------------------------------------------------

    async def handle(self, msg: IncomingMessage) -> str:
        """Answer one inbound message from any platform."""
        await self.remember(msg)
        if msg.command:
            name = ALIASES.get(msg.command.lower(), msg.command.lower())
            args = msg.text.strip()
            if name not in COMMANDS:
                name, args = parse_command(args)
        else:
            name, args = parse_command(msg.text)
        try:
            if name:
                return await self.run_command(name, args, msg)
            if not args:
                return HELP_TEXT
            return await self._ask(args, msg)
        except Exception as exc:  # noqa: BLE001 - always answer the human
            logger.exception("Failed to handle message on %s", msg.platform)
            return friendly_error(exc, self.app.board.tracker.name if self.app.board else "tracker")

    async def run_command(self, name: str, args: str, msg: IncomingMessage) -> str:
        app = self.app
        if name == "help":
            return HELP_TEXT
        if name == "health":
            return render_report(await app.board.report(), app.team.name)
        if name == "risks":
            report = await app.board.report()
            if not report.risks:
                return "No risks detected right now."
            return "\n".join(f"- {render_risk(r)}" for r in report.risks)
        if name == "actions":
            items = await app.memory.action_items("open")
            if not items:
                return "No open action items."
            return "**Open action items**\n" + "\n".join(
                f"- #{a['id']} {a['description']} - {a['owner'] or 'no owner'}"
                + (f" (due {a['due']}{', OVERDUE' if a['overdue'] else ''})" if a["due"] else "")
                for a in items
            )
        if name == "update":
            return await self._standup_update(args, msg)
        if name == "standup" and app.agent is None:
            day = app.team.today()
            updates = await app.memory.standups(day)
            posted = {u["person"].lower() for u in updates}
            missing = [m.name for m in app.team.members if m.delivers and m.name.lower() not in posted]
            return render_standups(updates, missing, day.isoformat())
        if name == "decide":
            if not args:
                return "What decision should the council weigh? e.g. `decide pull SB-19 into this sprint?`"
            if app.council is None:
                return await self._ask(f"Help us decide: {args}", msg)
            result = await app.council.deliberate(args)
            return result.get("ruling") or result.get("error", "The council could not reach a ruling.")
        instruction = CEREMONIES[name]
        if args:
            instruction += f"\n\nAdditional context from {self._speaker(msg) or 'the user'}: {args}"
        return await self._ask(instruction, msg)

    async def _standup_update(self, args: str, msg: IncomingMessage) -> str:
        person = self._speaker(msg)
        parsed = parse_standup(args)
        if parsed is None:
            if self.app.agent is not None and args:
                return await self._ask(f"Here is my standup update, please record it: {args}", msg)
            return "Format: `update yesterday: ... today: ... blockers: ...`"
        if not person:
            return "I couldn't tell who you are on this platform; add yourself to the team profile."
        await self.app.memory.record_standup(
            person, parsed["yesterday"], parsed["today"], parsed["blockers"],
            day=self.app.team.today(), source=msg.platform,
        )
        reply = f"Thanks {person}, your standup update is recorded."
        if has_blocker(parsed["blockers"]):
            reply += f" I've noted the blocker (\"{parsed['blockers']}\") and will raise it in the summary."
        return reply
