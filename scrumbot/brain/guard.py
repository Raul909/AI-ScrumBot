"""Action guard: human-in-the-loop control over writes to the team's tools.

Autonomy levels (``AUTONOMY``):

* ``read_only``  -- the agent can read and advise but never writes.
* ``confirm``    -- (default) writes are *proposed*; they run only when a human
  confirms in a **later** message of the **same** conversation, within 30 min.
* ``autonomous`` -- writes run immediately.

The turn check is enforced in code, not left to the prompt: a model that tries
to propose and confirm in one breath is refused.
"""
from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List

from scrumbot.brain.context import current_context

logger = logging.getLogger(__name__)

Executor = Callable[[], Awaitable[Any]]


@dataclass
class PendingAction:
    id: str
    summary: str
    conversation: str
    created_turn: int
    requested_by: str
    execute: Executor
    created_at: float = field(default_factory=time.monotonic)


class ActionGuard:
    def __init__(self, autonomy: str = "confirm", ttl_seconds: float = 1800) -> None:
        if autonomy not in ("read_only", "confirm", "autonomous"):
            raise ValueError(f"unknown autonomy level {autonomy!r}")
        self.autonomy = autonomy
        self._ttl = ttl_seconds
        self._pending: Dict[str, PendingAction] = {}

    @property
    def can_write(self) -> bool:
        return self.autonomy != "read_only"

    def describe(self) -> str:
        return {
            "read_only": "read-only: you may advise but must not change any work item",
            "confirm": "confirm: changes are proposed and run only after a human explicitly confirms in a later message",
            "autonomous": "autonomous: you may make changes directly; still restate exactly what you changed",
        }[self.autonomy]

    def _expire(self) -> None:
        cutoff = time.monotonic() - self._ttl
        for key in [k for k, a in self._pending.items() if a.created_at < cutoff]:
            del self._pending[key]

    async def submit(self, summary: str, execute: Executor) -> Dict[str, Any]:
        """Run or propose a write according to the autonomy level."""
        if self.autonomy == "read_only":
            return {"status": "refused", "reason": "ScrumBot is in read-only mode; suggest the change instead."}
        if self.autonomy == "autonomous":
            result = await execute()
            logger.info("Executed: %s", summary)
            return {"status": "done", "summary": summary, "result": result}

        self._expire()
        ctx = current_context()
        action = PendingAction(
            id=secrets.token_hex(3),
            summary=summary,
            conversation=ctx.key,
            created_turn=ctx.turn,
            requested_by=ctx.user_name or ctx.user_id or "someone",
            execute=execute,
        )
        self._pending[action.id] = action
        return {
            "status": "awaiting_confirmation",
            "action_id": action.id,
            "summary": summary,
            "instruction": (
                "Nothing has changed yet. Tell the user exactly what will change and ask them to "
                f"confirm action {action.id}. Only call confirm_action after they agree in a later message."
            ),
        }

    async def confirm(self, action_id: str) -> Dict[str, Any]:
        self._expire()
        ctx = current_context()
        action = self._pending.get(action_id.strip())
        if action is None:
            return {"status": "error", "error": f"no pending action '{action_id}' (it may have expired)"}
        if action.conversation != ctx.key:
            return {"status": "error", "error": "that action was proposed in a different conversation"}
        if ctx.turn <= action.created_turn:
            return {
                "status": "error",
                "error": "a human must confirm in their next message; do not confirm on their behalf",
            }
        del self._pending[action.id]
        result = await action.execute()
        logger.info("Confirmed by %s: %s", ctx.user_name or ctx.user_id, action.summary)
        return {"status": "done", "summary": action.summary, "result": result}

    def cancel(self, action_id: str) -> bool:
        return self._pending.pop(action_id.strip(), None) is not None

    def pending_for(self, conversation: str) -> List[PendingAction]:
        self._expire()
        return [a for a in self._pending.values() if a.conversation == conversation]
