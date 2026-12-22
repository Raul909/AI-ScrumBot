"""Write guardrails: the bot proposes, a human confirms in a later turn."""
from __future__ import annotations

import pytest

from scrumbot.brain.context import ConversationContext, reset_context, set_context
from scrumbot.brain.guard import ActionGuard


def _in(ctx: ConversationContext):
    return set_context(ctx)


async def test_confirm_requires_a_later_human_turn() -> None:
    guard = ActionGuard("confirm")
    calls = []

    async def execute():
        calls.append(1)
        return "moved"

    token = _in(ConversationContext(platform="slack", channel_id="C1", user_name="alice", turn=1))
    proposal = await guard.submit("Move SB-1 to done", execute)
    assert proposal["status"] == "awaiting_confirmation" and calls == []
    # The model must not confirm on the human's behalf in the same turn.
    assert (await guard.confirm(proposal["action_id"]))["status"] == "error"
    reset_context(token)

    token = _in(ConversationContext(platform="slack", channel_id="OTHER", user_name="mallory", turn=5))
    assert "different conversation" in (await guard.confirm(proposal["action_id"]))["error"]
    reset_context(token)

    token = _in(ConversationContext(platform="slack", channel_id="C1", user_name="alice", turn=2))
    result = await guard.confirm(proposal["action_id"])
    reset_context(token)
    assert result == {"status": "done", "summary": "Move SB-1 to done", "result": "moved"}
    assert calls == [1]


async def test_read_only_and_autonomous_modes() -> None:
    async def execute():
        return "ok"

    assert (await ActionGuard("read_only").submit("x", execute))["status"] == "refused"
    assert (await ActionGuard("autonomous").submit("x", execute))["status"] == "done"
    with pytest.raises(ValueError):
        ActionGuard("yolo")


async def test_cancel_and_pending() -> None:
    guard = ActionGuard("confirm")

    async def execute():
        return None

    proposal = await guard.submit("Close sprint", execute)
    assert len(guard.pending_for(ConversationContext().key)) == 1
    assert guard.cancel(proposal["action_id"])
    assert guard.pending_for(ConversationContext().key) == []
