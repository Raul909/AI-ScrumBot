"""Start every configured surface against one shared app.

Nothing is hardcoded to a platform: each surface starts only when its settings
are present, they all share one :class:`~scrumbot.app.ScrumBotApp`, and the
process runs until any surface exits (then everything unwinds cleanly).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, List, Tuple

from scrumbot.app import ScrumBotApp

logger = logging.getLogger(__name__)


async def run_services(
    app: ScrumBotApp,
    *,
    discord: bool = True,
    gateway: bool = True,
    scheduler: bool = True,
    mcp_http: bool = False,
) -> None:
    s = app.settings
    jobs: List[Tuple[str, Awaitable[None]]] = []
    closers = []

    slack = None
    if s.slack_bot_token:
        from scrumbot.channels.slack import SlackClient

        slack = SlackClient(s.slack_bot_token)
        app.notifications.register("slack", slack.post_message)
        closers.append(slack.aclose)
        if not s.slack_signing_secret:
            logger.warning("SLACK_BOT_TOKEN set without SLACK_SIGNING_SECRET: Slack is send-only.")

    telegram = None
    if s.telegram_bot_token:
        from scrumbot.channels.telegram import TelegramClient, run_polling

        telegram = TelegramClient(s.telegram_bot_token)
        app.notifications.register("telegram", telegram.send_message)
        closers.append(telegram.aclose)
        if not s.telegram_webhook_secret:
            jobs.append(("telegram", run_polling(app, telegram)))

    bot = None
    if discord and s.discord_token:
        try:
            from scrumbot.channels.discord_bot import ScrumBot
        except ImportError:
            logger.error("DISCORD_TOKEN is set but discord.py is missing: pip install 'scrumbot[discord]'")
        else:
            bot = ScrumBot(app)
            jobs.append(("discord", bot.start(s.discord_token)))

    if gateway:
        from scrumbot.gateway import create_gateway, serve_gateway

        jobs.append(("gateway", serve_gateway(app, create_gateway(app, slack=slack, telegram=telegram))))

    if scheduler:
        from scrumbot.scheduler import Scheduler

        jobs.append(("scheduler", Scheduler(app).run_forever()))

    if mcp_http:
        from scrumbot.mcp_server.server import serve

        transport = s.mcp_transport if s.mcp_transport != "stdio" else "http"
        jobs.append(("mcp", serve(app, transport, s.mcp_host, s.mcp_port)))

    if not jobs:
        raise SystemExit("Nothing to run: configure a chat platform, the gateway or the scheduler.")

    logger.info("Starting: %s", ", ".join(name for name, _ in jobs))
    tasks = [asyncio.create_task(coro, name=name) for name, coro in jobs]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if (exc := task.exception()) is not None:
                raise exc
    finally:
        for task in tasks:
            task.cancel()
        if bot is not None and not bot.is_closed():
            await bot.close()
        for close in closers:
            await close()
