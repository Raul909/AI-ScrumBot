"""The brain end to end, with a scripted LLM: tools run against the real demo board,
writes need a human confirmation in a later turn, and invented items are caught."""
from __future__ import annotations

import json
from typing import Any, List

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from scrumbot.brain.agent import ScrumAgent, trim_history
from scrumbot.brain.briefing import BriefingBuilder
from scrumbot.brain.context import ConversationContext
from scrumbot.brain.tools import BrainServices, build_tools
from scrumbot.core.models import ItemState


class ScriptedLLM(BaseChatModel):
    """Replies from a script; each step is an AIMessage or a fn(messages) -> AIMessage."""

    script: List[Any]
    seen: List[Any] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # noqa: D401 - tools are irrelevant to a script
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        step = self.script.pop(0)
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])


def _call(name: str, args: dict | None = None, call_id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": call_id}])


def _agent(app, llm: ScriptedLLM, usage: list | None = None) -> ScrumAgent:
    services = BrainServices(board=app.board, team=app.team, memory=app.memory, guard=app.guard)

    async def known_keys():
        return [i.ref for i in (await app.board.data()).items]

    async def on_usage(u):
        if usage is not None:
            usage.append(u)

    return ScrumAgent(
        llm, build_tools(services), checkpointer=InMemorySaver(),
        briefing=BriefingBuilder(app.board, app.team, app.memory, app.guard),
        known_keys=known_keys, on_usage=on_usage,
    )


async def test_agent_uses_tools_and_briefing(demo_app) -> None:
    def answer(messages):
        tool = next(m for m in messages if isinstance(m, ToolMessage))
        health = json.loads(tool.content)
        return AIMessage(
            content=f"Health is {health['health_score']}/100. SB-11 is blocked.",
            usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        )

    llm = ScriptedLLM(script=[_call("sprint_health"), answer])
    usage: list = []
    agent = _agent(demo_app, llm, usage)
    reply = await agent.ask("How is the sprint?", ConversationContext(platform="slack", channel_id="C1", user_name="Alice"))

    assert reply.startswith("Health is ") and "SB-11" in reply
    system = llm.seen[0][0].content
    assert "Sprint 7" in system and "Test Team" in system  # live briefing is in the prompt
    assert llm.seen[0][-1].content == "[Alice] How is the sprint?"
    assert usage and usage[0]["total_tokens"] == 120


async def test_grounding_catches_invented_items(demo_app) -> None:
    llm = ScriptedLLM(script=[
        AIMessage(content="SB-999 is the riskiest item."),
        AIMessage(content="SB-11 is the riskiest item."),
    ])
    reply = await _agent(demo_app, llm).ask("What's riskiest?")
    assert reply == "SB-11 is the riskiest item."
    assert "[grounding check]" in llm.seen[1][-1].content and "SB-999" in llm.seen[1][-1].content


async def test_unverifiable_items_are_flagged(demo_app) -> None:
    llm = ScriptedLLM(script=[AIMessage(content="See SB-404."), AIMessage(content="See SB-404 again.")])
    reply = await _agent(demo_app, llm).ask("Anything else?")
    assert "could not verify SB-404" in reply


async def test_keys_the_user_named_are_not_treated_as_invented(demo_app) -> None:
    llm = ScriptedLLM(script=[AIMessage(content="SB-999 is not on the board; did you mean SB-11?")])
    reply = await _agent(demo_app, llm).ask("Tell me about SB-999")
    assert reply == "SB-999 is not on the board; did you mean SB-11?"
    assert len(llm.seen) == 1  # no grounding rewrite pass


async def test_briefing_only_chases_people_who_deliver(demo_app) -> None:
    llm = ScriptedLLM(script=[AIMessage(content="Morning.")])
    await _agent(demo_app, llm).ask("hi")
    line = next(ln for ln in llm.seen[0][0].content.splitlines() if "Today's standup" in ln)
    assert "0/4 checked in" in line and "Priya Shah" not in line


async def test_template_placeholders_are_rewritten(demo_app) -> None:
    llm = ScriptedLLM(script=[
        AIMessage(content="Hi [Your Name], SB-11 is blocked."),
        AIMessage(content="Hi Alice, SB-11 is blocked."),
    ])
    reply = await _agent(demo_app, llm).ask("Status?", ConversationContext(user_name="Alice"))
    assert reply == "Hi Alice, SB-11 is blocked."
    assert "[hygiene check]" in llm.seen[1][-1].content


async def test_writes_need_confirmation_in_a_later_turn(demo_app) -> None:
    ctx = ConversationContext(platform="teams", channel_id="T1", user_name="Bob Martin")
    proposal: dict = {}

    def relay(messages):
        result = json.loads(next(m for m in reversed(messages) if isinstance(m, ToolMessage)).content)
        proposal.update(result)
        return AIMessage(content=f"I'll move SB-11 to Done once you confirm action {result.get('action_id')}.")

    def confirm(_messages):
        return _call("confirm_action", {"action_id": proposal["action_id"]}, "c2")

    llm = ScriptedLLM(script=[
        _call("update_work_item", {"item_id": "SB-11", "status": "Done"}),
        relay,
        confirm,
        AIMessage(content="Done: SB-11 is now Done."),
    ])
    agent = _agent(demo_app, llm)

    await agent.ask("Move SB-11 to done", ctx)
    assert proposal["status"] == "awaiting_confirmation"
    assert (await demo_app.board.find_item("SB-11")).state is ItemState.BLOCKED  # nothing changed yet

    reply = await agent.ask("Yes, confirm", ctx)
    assert reply == "Done: SB-11 is now Done."
    assert (await demo_app.board.find_item("SB-11")).state is ItemState.DONE


async def test_budget_and_tool_errors_fail_soft(demo_app) -> None:
    async def over_budget():
        return "Budget used up."

    llm = ScriptedLLM(script=[])
    agent = _agent(demo_app, llm)
    agent._budget_check = over_budget
    assert await agent.ask("hi") == "Budget used up."
    assert llm.seen == []

    llm = ScriptedLLM(script=[
        _call("get_work_item", {"item_id": "NOPE-1"}),
        lambda messages: AIMessage(content="I couldn't find that item: " + messages[-1].content[:40]),
    ])
    reply = await _agent(demo_app, llm).ask("Show NOPE-1")
    assert reply.startswith("I couldn't find that item")


def test_trim_history_keeps_whole_turns() -> None:
    from langchain_core.messages import HumanMessage

    history = []
    for i in range(5):
        history += [HumanMessage(content=f"q{i}"), _call("sprint_health", call_id=f"c{i}"),
                    ToolMessage(content="{}", tool_call_id=f"c{i}"), AIMessage(content=f"a{i}")]
    trimmed = trim_history(history, 2)
    assert isinstance(trimmed[0], HumanMessage) and trimmed[0].content == "q3"
    assert len(trimmed) == 8


class SeatLLM(BaseChatModel):
    """Answers as whichever council seat the system prompt names; the Risk seat is down."""

    calls: List[Any] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "seats"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        system = messages[0].content
        self.calls.append(system)
        if "You are the Risk seat" in system:
            raise RuntimeError("provider timeout")
        if "You chair" in system:
            text = "Decision: Do not pull SB-19 in.\n" + ("Risk seat absent" if "Seats unavailable: Risk" in messages[1].content else "")
        else:
            seat = system.split("You are the ")[1].split(" seat")[0]
            text = f"Position: {seat} says finish SB-11 first."
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


async def test_council_is_grounded_and_survives_a_failed_seat(demo_app) -> None:
    from scrumbot.brain.council import Council

    llm = SeatLLM()
    result = await Council(llm, demo_app.board, demo_app.memory, demo_app.team).deliberate(
        "Should we pull Refunds into this sprint?"
    )
    assert set(result["seats"]) == {"Delivery", "Product", "Team"}
    assert result["unavailable_seats"] == ["Risk"]
    assert result["ruling"].startswith("Decision:") and "Risk seat absent" in result["ruling"]
    facts = llm.calls[0]
    assert "Sprint 7" in facts and "Refunds" in facts  # live board facts, including the related item
