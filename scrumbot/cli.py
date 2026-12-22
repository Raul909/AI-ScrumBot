"""``scrumbot`` command-line interface.

    scrumbot init      scaffold .env and config/ in the current folder
    scrumbot demo      load a realistic demo sprint into the built-in board
    scrumbot chat      talk to your Scrum Master in the terminal
    scrumbot health    instant sprint health report (no AI call)
    scrumbot doctor    check configuration and connectivity
    scrumbot run       start every configured surface (chat apps, API, scheduler)
    scrumbot mcp       serve ScrumBot over MCP (stdio by default)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from importlib import resources
from pathlib import Path
from typing import List, Optional

from scrumbot import __version__
from scrumbot.config import get_settings, setup_logging

logger = logging.getLogger(__name__)

TEMPLATES = {
    "env.example": ".env",
    "team.yaml": "config/team.yaml",
    "mcp_servers.yaml": "config/mcp_servers.yaml",
}


def _template(name: str) -> str:
    return resources.files("scrumbot.templates").joinpath(name).read_text(encoding="utf-8")


# --- commands ---------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    for template, target in TEMPLATES.items():
        path = Path(target)
        if path.exists() and not args.force:
            print(f"[skip] {target} exists (use --force to overwrite)")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_template(template), encoding="utf-8")
        print(f"[new]  {target}")
    print("\nNext: add one LLM key to .env, describe your team in config/team.yaml, then run:")
    print("  scrumbot demo && scrumbot chat      # try it on demo data")
    print("  scrumbot doctor                     # check your real setup")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.resolved_tracker() != "local":
        print(f"Demo data goes into the built-in board, but TRACKER resolves to '{settings.resolved_tracker()}'.")
        print("Run with TRACKER=local to try the demo.")
        return 1

    async def seed() -> str:
        from scrumbot.app import ScrumBotApp
        from scrumbot.core.render import render_report

        if args.reset and Path(settings.database_path).exists():
            Path(settings.database_path).unlink()
        app = ScrumBotApp(settings)
        await app.startup(with_agent=False)
        try:
            tracker = app.tracker
            if not await tracker.is_empty():  # type: ignore[attr-defined]
                return "The local board already has data (use --reset to start over).\n"
            await tracker.seed_demo()  # type: ignore[attr-defined]
            return render_report(await app.board.report(), "Demo team")
        finally:
            await app.shutdown()

    print(asyncio.run(seed()))
    print("\nNow try:  scrumbot chat   ->  'standup', 'what's at risk?', 'plan the next sprint'")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    async def report() -> str:
        from scrumbot.app import ScrumBotApp
        from scrumbot.core.render import render_report

        app = ScrumBotApp()
        await app.startup(with_agent=False)
        try:
            return render_report(await app.board.report(), app.team.name)
        finally:
            await app.shutdown()

    print(asyncio.run(report()))
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    async def repl() -> None:
        from scrumbot.app import ScrumBotApp
        from scrumbot.channels.base import IncomingMessage

        async with ScrumBotApp() as app:
            ai = "on" if app.agent else f"off ({app.llm_error or 'no LLM configured'})"
            print(f"ScrumBot {__version__} - team: {app.team.name} - tracker: {app.tracker.name} - AI: {ai}")
            print("Type 'help' for commands, 'exit' to quit.\n")
            while True:
                try:
                    text = await asyncio.to_thread(input, f"{args.user}> ")
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if text.strip().lower() in ("exit", "quit"):
                    break
                if not text.strip():
                    continue
                msg = IncomingMessage(text=text, platform="cli", channel_id="terminal", user_name=args.user, user_id=args.user)
                print(f"\n{await app.conversation.handle(msg)}\n")

    asyncio.run(repl())
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    async def diagnose() -> bool:
        from scrumbot.app import ScrumBotApp
        from scrumbot.llm import resolve_model
        from scrumbot.scheduler import Scheduler

        s = get_settings()
        ok = True
        print(f"ScrumBot {__version__} doctor (Python {sys.version.split()[0]})\n")
        team_file = Path(s.team_config_path)
        print(("[ok]   " if team_file.exists() else "[warn] ") + f"Team profile: {s.team_config_path}"
              + ("" if team_file.exists() else " not found - using defaults (run `scrumbot init`)"))

        app = ScrumBotApp(s)
        try:
            await app.startup()
        except Exception as exc:  # noqa: BLE001
            print(f"[fail] Startup: {exc}")
            return False
        try:
            print(f"[ok]   Team: {app.team.name} ({len(app.team.members)} members, tz {app.team.schedule.timezone})")
            try:
                summary = await app.tracker.check()
                print(f"[ok]   Tracker: {app.tracker.name} - {summary}")
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(f"[fail] Tracker: {app.tracker.name} - {exc}")
            if app.agent:
                provider, model = resolve_model(settings=s)
                print(f"[ok]   Brain: {provider}:{model} with {len(app.agent.tools)} tools")
            else:
                print(f"[warn] Brain: AI conversation off - {app.llm_error or 'no LLM configured'}")
            print(f"[ok]   Autonomy: {s.autonomy}")
            platforms = {
                "Discord": bool(s.discord_token),
                "Slack": bool(s.slack_bot_token and s.slack_signing_secret),
                "Telegram": bool(s.telegram_bot_token),
                "Teams": bool(s.teams_hmac_secret or s.teams_webhook_url),
                "REST API": bool(s.api_token),
                "Tracker webhooks": bool(s.webhook_secret),
            }
            enabled = [k for k, v in platforms.items() if v]
            print(("[ok]   " if enabled else "[warn] ") + "Surfaces: " + (", ".join(enabled) or "none yet (CLI and MCP always work)"))
            jobs = Scheduler(app).jobs()
            if app.team.notify:
                print(f"[ok]   Scheduler: {', '.join(jobs)} -> {', '.join(app.team.notify)}")
            else:
                print("[warn] Scheduler: no `notify` targets in the team profile, proactive messages are off")
            if app.external_tools:
                print(f"[ok]   External MCP tools: {len(app.external_tools)}")
            if s.chat_history_enabled:
                print(("[ok]   " if app.chat_history else "[warn] ") + "Chat history: "
                      + ("on" if app.chat_history else "requested but unavailable (pip install 'scrumbot[memory]')"))
        finally:
            await app.shutdown()
        return ok

    return 0 if asyncio.run(diagnose()) else 1


def cmd_run(args: argparse.Namespace) -> int:
    async def main() -> None:
        from scrumbot.app import ScrumBotApp
        from scrumbot.runtime import run_services

        async with ScrumBotApp() as app:
            await run_services(
                app,
                discord=not args.no_discord,
                gateway=not args.no_gateway,
                scheduler=not args.no_scheduler,
                mcp_http=args.mcp,
            )

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Shutting down.")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from scrumbot.mcp_server.server import run

    run(args.transport)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scrumbot", description="ScrumBot - an AI Scrum Master for any team.")
    parser.add_argument("--version", action="version", version=f"scrumbot {__version__}")
    parser.add_argument("--log-level", default=None, help="DEBUG, INFO, WARNING (default from LOG_LEVEL)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="scaffold .env and config/")
    p.add_argument("--force", action="store_true", help="overwrite existing files")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("demo", help="load a demo sprint into the built-in board")
    p.add_argument("--reset", action="store_true", help="wipe the local database first")
    p.set_defaults(fn=cmd_demo)

    p = sub.add_parser("chat", help="talk to ScrumBot in the terminal")
    p.add_argument("--user", default="me", help="your name as the team profile knows it")
    p.set_defaults(fn=cmd_chat)

    sub.add_parser("health", help="instant sprint health report").set_defaults(fn=cmd_health)
    sub.add_parser("doctor", help="check configuration and connectivity").set_defaults(fn=cmd_doctor)

    p = sub.add_parser("run", help="start all configured surfaces")
    p.add_argument("--no-discord", action="store_true")
    p.add_argument("--no-gateway", action="store_true", help="don't start the HTTP gateway")
    p.add_argument("--no-scheduler", action="store_true")
    p.add_argument("--mcp", action="store_true", help="also serve MCP over HTTP")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("mcp", help="serve ScrumBot over MCP")
    p.add_argument("--transport", choices=["stdio", "http", "sse"], default=None)
    p.set_defaults(fn=cmd_mcp)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    # Interactive commands report problems themselves; keep logs out of the way.
    quiet = {"doctor": "ERROR", "health": "ERROR", "demo": "ERROR", "init": "ERROR", "chat": "ERROR"}
    setup_logging(args.log_level or quiet.get(args.command))
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
