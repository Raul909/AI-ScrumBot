"""Who is talking, where, and on which turn.

Set once per agent turn and read by tools through a context variable, so tools
can resolve "me", attribute standup updates, and let the action guard tie
confirmations to the right conversation -- without threading parameters through
the LLM.
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ConversationContext:
    platform: str = "api"
    channel_id: str = "default"
    thread_id: Optional[str] = None
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    turn: int = 0

    @property
    def key(self) -> str:
        """Stable conversation key (also the memory thread id)."""
        base = f"{self.platform}:{self.channel_id}"
        return f"{base}:{self.thread_id}" if self.thread_id else base


# ConversationContext is a frozen dataclass, so a shared default is safe.
_current: ContextVar[ConversationContext] = ContextVar("scrumbot_context", default=ConversationContext())  # noqa: B039


def current_context() -> ConversationContext:
    return _current.get()


def set_context(ctx: ConversationContext) -> Token:
    return _current.set(ctx)


def reset_context(token: Token) -> None:
    _current.reset(token)
