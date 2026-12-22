"""Tracker adapters and the factory that picks one from settings."""
from __future__ import annotations

import base64
from typing import Optional

from scrumbot.config import Settings
from scrumbot.http import HttpApi
from scrumbot.memory.db import Database
from scrumbot.team import TeamProfile
from scrumbot.trackers.base import NotSupported, Tracker

__all__ = ["NotSupported", "Tracker", "build_tracker"]


def _http(settings: Settings, base_url: str, name: str, **kwargs) -> HttpApi:
    return HttpApi(
        base_url,
        timeout=settings.http_timeout_seconds,
        max_retries=settings.http_max_retries,
        max_connections=settings.http_max_connections,
        name=name,
        **kwargs,
    )


def _require(settings: Settings, *names: str) -> None:
    missing = [n.upper() for n in names if not getattr(settings, n)]
    if missing:
        raise ValueError(f"missing configuration: {', '.join(missing)}")


async def build_tracker(
    settings: Settings, team: TeamProfile, db: Optional[Database] = None
) -> Tracker:
    """Instantiate the configured tracker adapter."""
    kind = settings.resolved_tracker()

    if kind == "jira":
        _require(settings, "jira_base_url", "jira_api_token")
        from scrumbot.trackers.jira import JiraTracker

        auth = None
        headers = {"Accept": "application/json"}
        if settings.jira_email:
            auth = (settings.jira_email, settings.jira_api_token)
        else:
            headers["Authorization"] = f"Bearer {settings.jira_api_token}"
        return JiraTracker(
            _http(settings, settings.jira_base_url, "jira", headers=headers, auth=auth),  # type: ignore[arg-type]
            base_url=settings.jira_base_url,  # type: ignore[arg-type]
            project_key=settings.jira_project_key,
            jql=settings.jira_jql,
            points_field=settings.jira_story_points_field,
            sprint_field=settings.jira_sprint_field,
        )

    if kind == "linear":
        _require(settings, "linear_api_key", "linear_team_key")
        from scrumbot.trackers.linear import LinearTracker

        key = settings.linear_api_key or ""
        header = key if key.startswith("lin_api_") else f"Bearer {key}"
        return LinearTracker(
            _http(settings, "https://api.linear.app/graphql", "linear", headers={"Authorization": header}),
            team_key=settings.linear_team_key,  # type: ignore[arg-type]
        )

    if kind == "github":
        _require(settings, "github_token", "github_repo")
        from scrumbot.trackers.github import GitHubTracker

        return GitHubTracker(
            _http(
                settings,
                settings.github_api_url,
                "github",
                headers={
                    "Authorization": f"Bearer {settings.github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            ),
            repo=settings.github_repo,  # type: ignore[arg-type]
            sprint_length_days=team.sprint_length_days,
        )

    if kind == "azure":
        _require(settings, "azure_devops_org_url", "azure_devops_project", "azure_devops_pat")
        from scrumbot.trackers.azure import AzureBoardsTracker

        token = base64.b64encode(f":{settings.azure_devops_pat}".encode()).decode()
        return AzureBoardsTracker(
            _http(settings, settings.azure_devops_org_url, "azure", headers={"Authorization": f"Basic {token}"}),  # type: ignore[arg-type]
            org_url=settings.azure_devops_org_url,  # type: ignore[arg-type]
            project=settings.azure_devops_project,  # type: ignore[arg-type]
            team=settings.azure_devops_team,
            wiql=settings.azure_devops_wiql,
            points_field=settings.azure_devops_points_field,
            story_type=settings.azure_devops_story_type,
        )

    if kind == "devops":
        _require(settings, "devops_api_url")
        from scrumbot.trackers.devops import DevOpsTracker

        headers = {"Content-Type": "application/json"}
        if settings.bot_api_key:
            headers["Authorization"] = f"Bearer {settings.bot_api_key}"
        return DevOpsTracker(_http(settings, settings.devops_api_url, "devops", headers=headers))  # type: ignore[arg-type]

    from scrumbot.trackers.local import LocalTracker

    return await LocalTracker(db or Database(settings.database_path), prefix=settings.local_key_prefix).init()
