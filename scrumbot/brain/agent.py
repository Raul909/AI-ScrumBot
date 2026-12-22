"""The reasoning loop.

A small, explicit LangGraph state machine (model <-> tools) rather than a
prebuilt black box, so every behaviour that matters is visible and tested:

* a **fresh situation briefing** is injected into the system prompt each turn
  (state that is replaced, never accumulated in history);
* history is **trimmed at human-turn boundaries** and **older tool results are
  compacted**, so context stays bounded without orphaning a tool call;
* a **fallback ladder** of models takes over when the lead model errors;
* turns are **serialised per conversation**, and the turn counter feeds the
  action guard, which refuses same-turn confirmations;
* a **grounding pass** checks every work-item key in the reply against the board
  and gives the model one chance to correct itself before anything is sent;
* token usage is **metered** and a daily budget is enforced;
* runaway tool loops are cut off by a recursion limit with a graceful answer.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import replace
from typing import (
    Annotated,
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    TypedDict,
)

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from scrumbot.brain.context import ConversationContext, reset_context, set_context
from scrumbot.brain.grounding import clean_outbound, has_placeholder, unknown_references
from scrumbot.brain.prompts import SYSTEM_PROMPT

logger = logging.getLogger(__name__)

Briefing = Callable[[ConversationContext], Awaitable[str]]
KnownKeys = Callable[[], Awaitable[Iterable[str]]]
UsageHook = Callable[[Dict[str, Any]], Awaitable[None]]
BudgetCheck = Callable[[], Awaitable[Optional[str]]]

_LATEST_TOOL_CHARS = 8000
_OLDER_TOOL_CHARS = 600


class AgentState(TypedDict):
    messages: Annotated[List[BaseMessage], add_messages]
    briefing: str


def trim_history(messages: Sequence[BaseMessage], max_turns: int) -> List[BaseMessage]:
    """Keep the last ``max_turns`` human turns (and everything after them)."""
    human_positions = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if len(human_positions) <= max_turns:
        return list(messages)
    return list(messages[human_positions[-max_turns]:])


def compact_tool_results(
    messages: Sequence[BaseMessage],
    latest_chars: int = _LATEST_TOOL_CHARS,
    older_chars: int = _OLDER_TOOL_CHARS,
) -> List[BaseMessage]:
    """Shrink tool outputs: generous for the latest tool round, terse for older ones."""
    last_call = max(
        (i for i, m in enumerate(messages) if isinstance(m, AIMessage) and m.tool_calls), default=-1
    )
    compacted: List[BaseMessage] = []
    for i, message in enumerate(messages):
        if isinstance(message, ToolMessage) and isinstance(message.content, str):
            limit = latest_chars if i > last_call else older_chars
            if len(message.content) > limit:
                message = message.model_copy(update={"content": message.content[:limit] + " ...[truncated]"})
        compacted.append(message)
    return compacted


def message_text(message: BaseMessage) -> str:
    """Extract plain text from a message whose content may be a list of blocks."""
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def _tool_error(exc: Exception) -> str:
    return f'{{"error": "{exc.__class__.__name__}: {str(exc)[:300]}"}}'


class ScrumAgent:
    def __init__(
        self,
        llm: Any,
        tools: Sequence[BaseTool],
        *,
        fallbacks: Sequence[Any] = (),
        checkpointer: Any = None,
        briefing: Optional[Briefing] = None,
        known_keys: Optional[KnownKeys] = None,
        on_usage: Optional[UsageHook] = None,
        budget_check: Optional[BudgetCheck] = None,
        system_prompt: str = SYSTEM_PROMPT,
        max_history_turns: int = 12,
        recursion_limit: int = 40,
    ) -> None:
        self.tools = list(tools)
        self._model = self._bind(llm)
        if fallbacks:
            self._model = self._model.with_fallbacks([self._bind(f) for f in fallbacks])
        self._briefing = briefing
        self._known_keys = known_keys
        self._on_usage = on_usage
        self._budget_check = budget_check
        self._system_prompt = system_prompt
        self._max_turns = max(1, max_history_turns)
        self._recursion_limit = recursion_limit
        self._turns: Dict[str, int] = defaultdict(int)
        self._locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

        graph = StateGraph(AgentState)
        graph.add_node("agent", self._call_model)
        graph.add_node("tools", ToolNode(self.tools, handle_tool_errors=_tool_error))
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", self._route, {"tools": "tools", END: END})
        graph.add_edge("tools", "agent")
        self._graph = graph.compile(checkpointer=checkpointer)

    def _bind(self, llm: Any) -> Any:
        return llm.bind_tools(self.tools) if self.tools else llm

    async def _call_model(self, state: AgentState) -> Dict[str, Any]:
        system = self._system_prompt
        if state.get("briefing"):
            system = f"{system}\n\n{state['briefing']}"
        history = compact_tool_results(trim_history(state["messages"], self._max_turns))
        response = await self._model.ainvoke([SystemMessage(content=system), *history])
        usage = getattr(response, "usage_metadata", None)
        if usage and self._on_usage is not None:
            try:
                await self._on_usage(dict(usage))
            except Exception:  # noqa: BLE001 - metering must never break a turn
                logger.exception("Usage hook failed")
        return {"messages": [response]}

    @staticmethod
    def _route(state: AgentState) -> str:
        last = state["messages"][-1]
        return "tools" if isinstance(last, AIMessage) and last.tool_calls else END

    async def _run(self, content: str, briefing: str, config: Dict[str, Any]) -> str:
        result = await self._graph.ainvoke(
            {"messages": [HumanMessage(content=content)], "briefing": briefing}, config=config
        )
        messages = result.get("messages", [])
        return message_text(messages[-1]).strip() if messages else ""

    async def _unknown_refs(self, reply: str, asked: str = "") -> List[str]:
        """Item keys in ``reply`` that are not on the board.

        Keys the user named themselves are exempt: answering "SB-999 doesn't
        exist" to a question about SB-999 is grounded, not invented.
        """
        if self._known_keys is None or not reply:
            return []
        try:
            known = list(await self._known_keys())
        except Exception:  # noqa: BLE001 - grounding is best-effort when the board is down
            return []
        found = unknown_references(reply, known)
        if found and asked:
            named = set(unknown_references(asked, known))
            found = [ref for ref in found if ref not in named]
        return found

    async def ask(self, text: str, ctx: Optional[ConversationContext] = None) -> str:
        """Run one conversational turn and return the reply text."""
        ctx = ctx or ConversationContext()
        if self._budget_check is not None:
            refusal = await self._budget_check()
            if refusal:
                return refusal
        key = ctx.key
        async with self._locks[key]:
            self._turns[key] += 1
            ctx = replace(ctx, turn=self._turns[key])
            token = set_context(ctx)
            try:
                briefing = ""
                if self._briefing is not None:
                    try:
                        briefing = await self._briefing(ctx)
                    except Exception:  # noqa: BLE001 - never block a turn on the briefing
                        logger.exception("Briefing failed")
                speaker = ctx.user_name or ctx.user_id
                content = f"[{speaker}] {text}" if speaker else text
                config = {"configurable": {"thread_id": key}, "recursion_limit": self._recursion_limit}
                try:
                    reply = await self._run(content, briefing, config)
                    unknown = await self._unknown_refs(reply, text)
                    if unknown:
                        logger.info("Grounding: reply cited unknown items %s; asking for a fix.", unknown)
                        reply = await self._run(
                            "[grounding check] Your last reply mentions "
                            + ", ".join(unknown)
                            + ", which do not exist on the board. Rewrite the reply using only items "
                            "returned by your tools (look them up if needed). Do not mention this check.",
                            briefing,
                            config,
                        )
                        still = await self._unknown_refs(reply, text)
                        if still:
                            reply += f"\n\n_Note: I could not verify {', '.join(still)} on the board._"
                    if has_placeholder(reply):
                        logger.info("Hygiene: reply contained template placeholders; asking for a fix.")
                        reply = await self._run(
                            "[hygiene check] Your last reply contains template placeholders such as [name] "
                            "or {{field}}. Rewrite it with the real values from the conversation or your "
                            "tools, or leave those parts out. Do not mention this check.",
                            briefing,
                            config,
                        )
                except GraphRecursionError:
                    logger.warning("Recursion limit hit in %s", key)
                    return (
                        "I went around in circles on that one. Could you narrow the request "
                        "(one item or one question at a time)?"
                    )
            finally:
                reset_context(token)
        return clean_outbound(reply)
