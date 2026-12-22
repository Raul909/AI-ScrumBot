"""Discord: slash commands, @mentions and DMs (``pip install 'scrumbot[discord]'``).

Every interaction defers immediately and the work runs on the shared queue, so
the gateway heartbeat is never blocked. Behaviour lives in the platform-neutral
:class:`~scrumbot.channels.base.ConversationService`; this module is transport.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from scrumbot.channels.base import IncomingMessage
from scrumbot.channels.notify import LIMITS, chunk_message

if TYPE_CHECKING:
    from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)

# (command, description, takes free-text details?)
SIMPLE_COMMANDS = [
    ("standup", "Synthesise today's standup", False),
    ("health", "Instant sprint health and risks", False),
    ("risks", "What needs attention right now", False),
    ("board", "Overview of the current board", False),
    ("workload", "Work in progress per person", False),
    ("flow", "Cycle time, throughput and ageing work", False),
    ("plan", "Facilitate sprint planning", True),
    ("refine", "Backlog refinement check", True),
    ("review", "Prepare the sprint review", True),
    ("retro", "Prepare and facilitate a retrospective", True),
    ("actions", "Open action items", False),
]


def _message(interaction: discord.Interaction, text: str, command: Optional[str] = None) -> IncomingMessage:
    return IncomingMessage(
        text=text,
        platform="discord",
        channel_id=str(interaction.channel_id),
        user_id=str(interaction.user.id),
        user_name=getattr(interaction.user, "display_name", str(interaction.user)),
        command=command,
    )


class ScrumBot(commands.Bot):
    def __init__(self, app: ScrumBotApp) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.app = app
        self._register_commands()

    async def _reply(self, interaction: discord.Interaction, msg: IncomingMessage) -> None:
        reply = await self.app.conversation.handle(msg)
        for chunk in chunk_message(reply, LIMITS["discord"]):
            await interaction.followup.send(chunk)

    async def _dispatch(self, interaction: discord.Interaction, msg: IncomingMessage) -> None:
        await interaction.response.defer(thinking=True)
        await self.app.queue.enqueue(self._reply, interaction, msg)

    def _register_commands(self) -> None:
        tree = self.tree

        def make_callback(command: str, takes_details: bool):
            # A factory closes over `command` without exposing it as a slash option.
            if takes_details:

                async def with_details(interaction: discord.Interaction, details: Optional[str] = None) -> None:
                    await self._dispatch(interaction, _message(interaction, details or "", command))

                return with_details

            async def without_details(interaction: discord.Interaction) -> None:
                await self._dispatch(interaction, _message(interaction, "", command))

            return without_details

        for name, description, takes_details in SIMPLE_COMMANDS:
            tree.add_command(
                app_commands.Command(name=name, description=description, callback=make_callback(name, takes_details))
            )

        @tree.command(name="ask", description="Ask your Scrum Master anything")
        async def ask(interaction: discord.Interaction, question: str) -> None:
            await self._dispatch(interaction, _message(interaction, question))

        @tree.command(name="update", description="Post your standup update")
        async def update(interaction: discord.Interaction, yesterday: str, today: str, blockers: str = "none") -> None:
            text = f"yesterday: {yesterday} today: {today} blockers: {blockers}"
            await self._dispatch(interaction, _message(interaction, text, "update"))

        @tree.command(name="decide", description="Convene the grounded decision council")
        async def decide(interaction: discord.Interaction, question: str) -> None:
            await self._dispatch(interaction, _message(interaction, question, "decide"))

        task = app_commands.Group(name="task", description="Work item commands")

        @task.command(name="create", description="Create a work item")
        async def task_create(interaction: discord.Interaction, title: str, description: Optional[str] = None) -> None:
            text = f"Create a task titled '{title}'" + (f" with description: {description}" if description else "")
            await self._dispatch(interaction, _message(interaction, text))

        @task.command(name="update", description="Change a work item's status")
        async def task_update(interaction: discord.Interaction, item: str, status: str) -> None:
            await self._dispatch(interaction, _message(interaction, f"Move {item} to {status}"))

        tree.add_command(task)

        @tree.command(name="confirm", description="Confirm a change ScrumBot proposed")
        async def confirm(interaction: discord.Interaction, action_id: str) -> None:
            await self._dispatch(interaction, _message(interaction, f"Yes, I confirm action {action_id}."))

    async def setup_hook(self) -> None:
        await self.tree.sync()
        self.app.notifications.register("discord", self.send_to_channel)
        logger.info("Discord commands synced.")

    async def on_ready(self) -> None:
        logger.info("Discord: logged in as %s", self.user)

    async def send_to_channel(self, channel_id: str, text: str) -> None:
        channel = self.get_channel(int(channel_id)) or await self.fetch_channel(int(channel_id))
        for chunk in chunk_message(text, LIMITS["discord"]):
            await channel.send(chunk)  # type: ignore[union-attr]

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.content.strip():
            return
        mentioned = self.user is not None and self.user in message.mentions
        is_dm = isinstance(message.channel, discord.DMChannel)
        text = message.content
        if self.user is not None:
            text = text.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "").strip()
        msg = IncomingMessage(
            text=text,
            platform="discord",
            channel_id=str(message.channel.id),
            user_id=str(message.author.id),
            user_name=getattr(message.author, "display_name", str(message.author)),
            message_id=str(message.id),
            timestamp=message.created_at.isoformat(),
        )
        if not (mentioned or is_dm):
            await self.app.conversation.remember(msg)  # passive recall only
            return

        async def answer() -> None:
            async with message.channel.typing():
                reply = await self.app.conversation.handle(msg)
            for chunk in chunk_message(reply, LIMITS["discord"]):
                await message.reply(chunk, mention_author=False)

        await self.app.queue.enqueue(answer)
