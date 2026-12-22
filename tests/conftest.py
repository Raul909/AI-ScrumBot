"""Shared fixtures: a deterministic clock, a team, and a fully wired app on the demo board."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from scrumbot.config import Settings
from scrumbot.team import Member, TeamProfile

NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)  # a Wednesday


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a developer's real keys or .env leak into tests."""
    for var in (
        "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "OLLAMA_BASE_URL", "NVIDIA_API_KEY",
        "SCRUM_AGENT_MODEL", "TRACKER", "JIRA_BASE_URL", "JIRA_API_TOKEN", "LINEAR_API_KEY", "LINEAR_TEAM_KEY", "GITHUB_TOKEN",
        "GITHUB_REPO", "AZURE_DEVOPS_ORG_URL", "DEVOPS_API_URL", "DISCORD_TOKEN", "API_TOKEN",
        "WEBHOOK_SECRET", "SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET", "TELEGRAM_BOT_TOKEN",
        "TEAMS_HMAC_SECRET", "TEAMS_WEBHOOK_URL", "MONGO_DB_URL",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def team() -> TeamProfile:
    return TeamProfile(
        name="Test Team",
        members=[
            Member(name="Alice Kim", role="Developer", handles={"slack": "UALICE", "github": "alicek"}),
            Member(name="Bob Martin", role="Developer", handles={"slack": "UBOB"}),
            Member(name="Chen Wei", role="Developer"),
            Member(name="Dana Lopez", role="QA Engineer"),
            Member(name="Priya Shah", role="Product Owner", capacity=0.5),
        ],
    )


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        tracker="local",
        database_path=str(tmp_path / "scrumbot.db"),
        team_config_path=str(tmp_path / "missing-team.yaml"),
        mcp_servers_config=str(tmp_path / "missing-mcp.yaml"),
        board_cache_seconds=0,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
async def demo_app(tmp_path: Path, team: TeamProfile):
    """A started app (no LLM) on the seeded demo board."""
    from scrumbot.app import ScrumBotApp

    app = ScrumBotApp(make_settings(tmp_path, api_token="test-token", webhook_secret="hook-secret"), team)
    await app.startup(with_agent=False)
    await app.tracker.seed_demo()  # type: ignore[attr-defined]
    try:
        yield app
    finally:
        await app.shutdown()
