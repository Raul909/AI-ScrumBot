"""Team profile: how *this* team works.

Secrets and infrastructure live in environment variables (:mod:`scrumbot.config`);
the team's working agreements, members, WIP limits and ceremony schedule live in a
small YAML file (``config/team.yaml`` by default). ``${VAR}`` references in the
YAML are expanded from the environment, so webhook URLs and ids never have to be
committed.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, field_validator

from scrumbot.core.models import ItemState

logger = logging.getLogger(__name__)

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def expand_env(value: Any) -> Any:
    """Recursively expand ``${VAR}`` / ``${VAR:-default}`` in strings."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    return value


_NON_DELIVERY = re.compile(r"product owner|scrum master|agile coach|manager|stakeholder|director|\bpo\b|\bsm\b", re.I)


class Member(BaseModel):
    """A team member and their identities on each platform."""

    name: str
    role: str = ""
    # platform -> id/username, e.g. {"slack": "U0123", "discord": "4242",
    # "jira": "alice@acme.io", "github": "alice"}
    handles: Dict[str, str] = Field(default_factory=dict)
    capacity: float = 1.0  # 1.0 = full time this sprint, 0.5 = half, 0 = away

    @property
    def is_developer(self) -> bool:
        """Builds the increment (POs, Scrum Masters and managers usually don't)."""
        return not _NON_DELIVERY.search(self.role or "")

    @property
    def delivers(self) -> bool:
        """A developer who is available this sprint."""
        return self.is_developer and self.capacity > 0

    def matches(self, value: str) -> bool:
        needle = value.strip().lower().lstrip("@")
        if not needle:
            return False
        if needle == self.name.lower() or needle == self.name.split()[0].lower():
            return True
        return any(needle == str(h).lower().lstrip("@") for h in self.handles.values())


class Schedule(BaseModel):
    """When ScrumBot acts on its own. ``"HH:MM"`` runs on workdays,
    ``"fri@16:30"`` runs weekly; ``null`` disables a job."""

    timezone: str = "UTC"
    workdays: List[str] = Field(default_factory=lambda: _WEEKDAYS[:5])
    standup_prompt: Optional[str] = "09:30"  # ask the team for async updates
    standup_followup: Optional[str] = "10:45"  # nudge people who haven't posted
    standup_digest: Optional[str] = "11:00"  # post the synthesised standup
    health_check: Optional[str] = "16:00"  # proactive risk digest (only if risky)
    planning_prep: Optional[str] = None  # e.g. "mon@09:00"
    review_prep: Optional[str] = None  # e.g. "fri@14:00"
    retro_prep: Optional[str] = None  # e.g. "fri@15:30"

    @field_validator("workdays")
    @classmethod
    def _valid_days(cls, days: List[str]) -> List[str]:
        cleaned = [d.strip().lower()[:3] for d in days]
        unknown = [d for d in cleaned if d not in _WEEKDAYS]
        if unknown:
            raise ValueError(f"unknown weekday(s): {unknown}")
        return cleaned

    @property
    def workday_numbers(self) -> set:
        return {_WEEKDAYS.index(d) for d in self.workdays}


class TeamProfile(BaseModel):
    """Everything ScrumBot knows about how the team works."""

    name: str = "The Team"
    methodology: str = "scrum"  # scrum | kanban
    sprint_length_days: int = 14
    wip_limit_per_person: int = 3
    stale_after_days: int = 3  # in-progress items idle this long are flagged
    large_item_points: float = 8  # items bigger than this should be split
    focus_factor: float = 0.8  # plan to this fraction of capacity
    working_agreements: List[str] = Field(default_factory=list)
    definition_of_done: List[str] = Field(default_factory=list)
    members: List[Member] = Field(default_factory=list)
    # raw tracker status name -> normalised state, for custom workflows
    status_map: Dict[str, ItemState] = Field(default_factory=dict)
    # default destinations for proactive messages: "slack:C0123",
    # "discord:1234", "telegram:-100123", "teams", "webhook:https://..."
    notify: List[str] = Field(default_factory=list)
    schedule: Schedule = Field(default_factory=Schedule)

    # --- time ----------------------------------------------------------------

    @property
    def tz(self) -> tzinfo:
        try:
            return ZoneInfo(self.schedule.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("Unknown timezone %r; using UTC.", self.schedule.timezone)
            return timezone.utc

    def now(self) -> datetime:
        """Current time in the team's timezone."""
        return datetime.now(self.tz)

    def today(self) -> date:
        """The team's calendar date (standups are keyed by this, not by UTC)."""
        return self.now().date()

    # --- lookups -------------------------------------------------------------

    def find_member(self, value: Optional[str]) -> Optional[Member]:
        """Find a member by name, first name or any platform handle."""
        if not value:
            return None
        for member in self.members:
            if member.matches(value):
                return member
        return None

    def resolve_speaker(
        self, platform: str, user_id: Optional[str], user_name: Optional[str]
    ) -> Optional[Member]:
        """Identify who is talking from their platform identity."""
        for member in self.members:
            handle = member.handles.get(platform)
            if handle and user_id and str(handle) == str(user_id):
                return member
        return self.find_member(user_name) if user_name else None

    def canonical_name(self, value: Optional[str]) -> Optional[str]:
        member = self.find_member(value)
        return member.name if member else value

    def tracker_handle(self, value: Optional[str], tracker: str) -> Optional[str]:
        """Translate a person reference into the tracker's identity for them."""
        member = self.find_member(value)
        if member is None:
            return value
        return member.handles.get(tracker) or member.name


def load_team_profile(path: Optional[str]) -> TeamProfile:
    """Load the team profile, falling back to sensible defaults."""
    if not path:
        return TeamProfile()
    file = Path(path)
    if not file.exists():
        logger.info("No team profile at %s; using defaults.", file)
        return TeamProfile()
    raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    # A key with only commented-out entries parses as null: treat it as unset.
    raw = {key: value for key, value in raw.items() if value is not None}
    profile = TeamProfile.model_validate(expand_env(raw))
    logger.info("Loaded team profile '%s' (%d members).", profile.name, len(profile.members))
    return profile
