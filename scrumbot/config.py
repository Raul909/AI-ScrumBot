"""Centralised configuration and logging.

A single :class:`Settings` object is the source of truth for every
environment-driven value: secrets, integrations and infrastructure. How the
*team* works (members, WIP limits, schedule) lives in the team profile instead
(:mod:`scrumbot.team`). Modules never read ``os.environ`` directly.

Every integration is opt-in: set its variables and it switches on.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import Literal, Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TrackerName = Literal["auto", "local", "devops", "jira", "linear", "github", "azure"]
Autonomy = Literal["read_only", "confirm", "autonomous"]


class Settings(BaseSettings):
    """Strongly-typed settings loaded from the environment / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # --- Brain ---------------------------------------------------------------
    # "auto" picks a provider from whichever API key is present.
    scrum_agent_model: str = "auto"
    # Comma-separated models tried in order when the lead model errors,
    # e.g. "openai:gpt-5.6-sol,ollama:llama3.1".
    scrum_agent_fallback_models: str = ""
    # Unset = provider default (some reasoning models reject a temperature).
    scrum_agent_temperature: Optional[float] = None
    # read_only: never writes to the tracker. confirm: proposes writes and
    # executes them only after a human says yes. autonomous: writes directly.
    autonomy: Autonomy = "confirm"
    max_history_turns: int = 12
    agent_recursion_limit: int = 40
    # Grounded multi-perspective council for consequential decisions.
    council_enabled: bool = True
    # Daily token budget across all LLM calls (0 = unlimited).
    llm_daily_token_budget: int = 0

    # --- LLM providers -------------------------------------------------------
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None  # any OpenAI-compatible endpoint
    # OpenAI's Responses API vs Chat Completions. Unset: Chat Completions whenever
    # OPENAI_BASE_URL is set (all compatible servers speak it), else the library default.
    openai_use_responses_api: Optional[bool] = None
    anthropic_api_key: Optional[str] = None
    google_api_key: Optional[str] = None
    nvidia_api_key: Optional[str] = None
    ollama_base_url: Optional[str] = None  # e.g. http://localhost:11434 (opts in to Ollama for "auto")
    azure_openai_endpoint: Optional[str] = None
    azure_openai_api_key: Optional[str] = None
    azure_openai_api_version: str = "2024-10-21"
    aws_region: Optional[str] = None

    # --- Team & storage ------------------------------------------------------
    team_config_path: str = "config/team.yaml"
    mcp_servers_config: str = "config/mcp_servers.yaml"
    database_path: str = "resources/scrumbot.db"
    board_cache_seconds: float = 60

    # --- Tracker -------------------------------------------------------------
    tracker: TrackerName = "auto"
    local_key_prefix: str = "SB"
    http_timeout_seconds: float = Field(
        15.0, validation_alias=AliasChoices("HTTP_TIMEOUT_SECONDS", "DEVOPS_TIMEOUT_SECONDS")
    )
    http_max_retries: int = Field(
        3, validation_alias=AliasChoices("HTTP_MAX_RETRIES", "DEVOPS_MAX_RETRIES")
    )
    http_max_connections: int = Field(
        20, validation_alias=AliasChoices("HTTP_MAX_CONNECTIONS", "DEVOPS_MAX_CONNECTIONS")
    )

    # Custom DevOps board API (ScrumBot v3 backend)
    devops_api_url: Optional[str] = None
    bot_api_key: Optional[str] = None

    # Jira Cloud
    jira_base_url: Optional[str] = None
    jira_email: Optional[str] = None
    jira_api_token: Optional[str] = None
    jira_project_key: Optional[str] = None
    jira_jql: Optional[str] = None
    jira_story_points_field: str = "customfield_10016"
    jira_sprint_field: str = "customfield_10020"

    # Linear
    linear_api_key: Optional[str] = None
    linear_team_key: Optional[str] = None

    # GitHub Issues
    github_token: Optional[str] = None
    github_repo: Optional[str] = None
    github_api_url: str = "https://api.github.com"

    # Azure DevOps Boards
    azure_devops_org_url: Optional[str] = None
    azure_devops_project: Optional[str] = None
    azure_devops_team: Optional[str] = None
    azure_devops_pat: Optional[str] = None
    azure_devops_wiql: Optional[str] = None
    azure_devops_points_field: str = "Microsoft.VSTS.Scheduling.StoryPoints"
    azure_devops_story_type: str = "User Story"

    # --- Chat platforms ------------------------------------------------------
    discord_token: Optional[str] = None
    # Legacy (v3) Discord channel ids; prefer `notify:` in the team profile.
    standup_channel_id: Optional[int] = None
    notify_channel_id: Optional[int] = None

    slack_bot_token: Optional[str] = None
    slack_signing_secret: Optional[str] = None

    telegram_bot_token: Optional[str] = None
    # Set to use webhook mode (also used to verify Telegram's calls);
    # without it the bot long-polls, which needs no public URL.
    telegram_webhook_secret: Optional[str] = None

    teams_hmac_secret: Optional[str] = None  # outgoing-webhook security token
    teams_webhook_url: Optional[str] = None  # incoming webhook / Workflows URL

    # --- HTTP gateway (REST API + platform webhooks) -------------------------
    gateway_host: str = Field("0.0.0.0", validation_alias=AliasChoices("GATEWAY_HOST", "WEBHOOK_HOST"))
    gateway_port: int = Field(8080, validation_alias=AliasChoices("GATEWAY_PORT", "WEBHOOK_PORT", "PORT"))
    api_token: Optional[str] = None  # bearer token for /v1/*; unset = REST API off
    webhook_secret: Optional[str] = None  # shared secret for tracker webhooks

    # --- MCP server ----------------------------------------------------------
    mcp_transport: Literal["stdio", "http", "sse"] = "stdio"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765

    # --- Optional capabilities -----------------------------------------------
    chat_history_enabled: bool = False  # needs scrumbot[memory]
    research_tools_enabled: bool = False  # needs scrumbot[research]
    chroma_db_path: str = "resources/chroma"
    chroma_collection: str = "chat_history"
    embedding_provider: Literal["fastembed", "openai"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    mongo_db_url: Optional[str] = None  # persistent conversation memory
    queue_workers: int = 4

    # --- Observability -------------------------------------------------------
    log_level: str = "INFO"

    # --- derived ---------------------------------------------------------------

    def resolved_tracker(self) -> str:
        """The tracker to use; ``auto`` picks the first one configured."""
        if self.tracker != "auto":
            return self.tracker
        if self.jira_base_url and self.jira_api_token:
            return "jira"
        if self.linear_api_key and self.linear_team_key:
            return "linear"
        if self.azure_devops_org_url and self.azure_devops_pat and self.azure_devops_project:
            return "azure"
        if self.github_token and self.github_repo:
            return "github"
        if self.devops_api_url:
            return "devops"
        return "local"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings`, constructed once and cached."""
    return Settings()


def setup_logging(level: Optional[str] = None) -> None:
    """Configure root logging once, idempotently."""
    resolved = (level or get_settings().log_level).upper()
    logging.basicConfig(
        level=getattr(logging, resolved, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if resolved != "DEBUG":
        for noisy in ("httpx", "httpcore", "discord", "chromadb", "uvicorn.access", "mcp", "fastmcp"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
