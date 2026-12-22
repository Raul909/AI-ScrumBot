"""Platform-neutral conversation handling, notifications and the scheduler."""
from __future__ import annotations

from datetime import datetime

import pytest

from scrumbot.channels.base import IncomingMessage, parse_command, parse_standup
from scrumbot.channels.notify import chunk_message, mention, parse_target, to_slack, webhook_payload
from scrumbot.scheduler import Scheduler, is_due, parse_slot
from scrumbot.team import Member


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("health", ("health", "")),
        ("/retro focus on testing", ("retro", "focus on testing")),
        ("!plan@ScrumBot", ("plan", "")),
        ("planning", ("plan", "")),
        ("health of the team is poor, why?", (None, "health of the team is poor, why?")),  # prose, not a command
        ("update yesterday: API today: UI blockers: none", ("update", "yesterday: API today: UI blockers: none")),
        ("update me on the sprint", (None, "update me on the sprint")),
        ("", (None, "")),
    ],
)
def test_parse_command(text, expected) -> None:
    assert parse_command(text) == expected


def test_parse_standup_variants() -> None:
    assert parse_standup("Yesterday: auth API; Today - login UI; Blockers: none") == {
        "yesterday": "auth API", "today": "login UI", "blockers": "none",
    }
    assert parse_standup("did: x\nnext: y") == {"yesterday": "x", "today": "y", "blockers": ""}
    assert parse_standup("just chatting") is None


async def test_deterministic_commands_work_without_an_llm(demo_app) -> None:
    handle = demo_app.conversation.handle
    health = await handle(IncomingMessage("health", platform="slack"))
    assert "Sprint 7" in health and "/100" in health
    assert "[HIGH]" in await handle(IncomingMessage("risks"))
    assert "not configured" in await handle(IncomingMessage("What should we focus on?"))
    assert "help" in (await handle(IncomingMessage(""))).lower()


async def test_standup_update_identifies_the_speaker(demo_app) -> None:
    msg = IncomingMessage("update yesterday: card vault today: 3DS blockers: PSP sandbox down",
                          platform="slack", user_id="UALICE", user_name="alice.k")
    reply = await demo_app.conversation.handle(msg)
    assert "Alice Kim" in reply and "blocker" in reply
    updates = await demo_app.memory.standups(demo_app.team.today())
    assert updates[0]["person"] == "Alice Kim" and updates[0]["source"] == "slack"

    digest = await demo_app.conversation.handle(IncomingMessage("", command="standup"))
    assert "Bob Martin" in digest  # still missing
    assert "Priya Shah" not in digest  # Product Owners aren't chased for standups


def test_message_formatting_helpers() -> None:
    assert to_slack("**Bold** [link](https://x.io)") == "*Bold* <https://x.io|link>"
    chunks = chunk_message("line\n" * 1000, 100)
    assert all(len(c) <= 100 for c in chunks) and "".join(chunks) == "line\n" * 1000
    assert mention(Member(name="A", handles={"slack": "U1"}), "slack") == "<@U1>"
    assert mention(Member(name="A"), "slack") == "A"
    assert parse_target("slack:C123") == ("slack", "C123")
    assert parse_target("https://hooks.slack.com/x") == ("webhook", "https://hooks.slack.com/x")
    assert webhook_payload("https://hooks.slack.com/services/x", "**hi**")[1] == "slack"
    assert webhook_payload("https://discord.com/api/webhooks/1/x", "hi") == ({"content": "hi"}, "discord")
    assert webhook_payload("https://chat.googleapis.com/v1/spaces/x", "hi")[1] == "google_chat"
    assert webhook_payload("https://prod-1.westus.logic.azure.com/workflows/x", "hi")[1] == "teams"


async def test_broadcast_hygiene_and_dedupe(demo_app) -> None:
    sent: list = []

    async def sender(channel, text):
        sent.append((channel, text))

    hub = demo_app.notifications
    hub.register("test", sender)
    assert await hub.broadcast(["test:A", "test:B"], "Sprint 7 health: 47/100") == 2
    assert await hub.broadcast(["test:A"], "Sprint 7 health: 47/100") == 0  # duplicate suppressed
    assert await hub.broadcast(["test:A"], "Hello [client name], ...") == 0  # template leak blocked
    assert await hub.broadcast(["nowhere:1"], "x") == 0
    assert [c for c, _ in sent] == ["A", "B"]


def test_schedule_slots() -> None:
    assert parse_slot("09:30") == (None, datetime(2026, 1, 1, 9, 30).time())
    assert parse_slot("Fri@16:30")[0] == 4
    wed_0945 = datetime(2026, 3, 11, 9, 45)
    weekdays = {0, 1, 2, 3, 4}
    assert is_due(wed_0945, parse_slot("09:30"), weekdays)
    assert not is_due(wed_0945, parse_slot("09:50"), weekdays)  # not yet
    assert not is_due(datetime(2026, 3, 11, 12, 0), parse_slot("09:30"), weekdays)  # missed the window
    assert not is_due(datetime(2026, 3, 14, 9, 45), parse_slot("09:30"), weekdays)  # Saturday
    assert not is_due(wed_0945, parse_slot("fri@09:30"), weekdays)


async def test_scheduler_runs_each_job_once_per_day(demo_app) -> None:
    sent: list = []

    async def sender(channel, text):
        sent.append(text)

    demo_app.notifications.register("test", sender)
    demo_app.team.notify = ["test:standup"]
    scheduler = Scheduler(demo_app)
    tz = demo_app.team.tz
    morning = datetime(2026, 3, 11, 9, 31, tzinfo=tz)

    assert await scheduler.tick(morning) == ["standup_prompt"]
    assert "standup" in sent[0].lower()
    assert await scheduler.tick(morning) == []  # persisted: never double-posts

    assert await scheduler.tick(datetime(2026, 3, 11, 10, 46, tzinfo=tz)) == ["standup_followup"]
    assert "Bob Martin" in sent[-1] and "SB-" in sent[-1]  # nudge shows their in-flight work

    assert await scheduler.tick(datetime(2026, 3, 11, 16, 1, tzinfo=tz)) == ["health_check"]
    assert "blocked" in sent[-1].lower()
