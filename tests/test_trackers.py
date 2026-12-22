"""Tracker adapters against recorded-shape API payloads (no network).

Each adapter must turn its tool's data into the same neutral model, so the brain
reasons identically whether a team uses Jira, Linear, GitHub, Azure Boards or a
custom API.
"""
from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest

from scrumbot.core.models import ItemState, ItemType, Priority, WorkItemUpdate, utcnow
from scrumbot.http import HttpApi, IntegrationError
from scrumbot.trackers.azure import AzureBoardsTracker
from scrumbot.trackers.base import NotSupported
from scrumbot.trackers.devops import DevOpsTracker
from scrumbot.trackers.github import GitHubTracker
from scrumbot.trackers.jira import JiraTracker
from scrumbot.trackers.linear import LinearTracker


class Router:
    """Answer requests by (METHOD, path fragment) and record them."""

    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.calls: list = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        for (method, fragment), response in self.routes.items():
            if request.method == method and fragment in str(request.url):
                payload = response(request, body) if callable(response) else response
                if isinstance(payload, httpx.Response):
                    return payload
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={"error": "no route"})

    def api(self, base: str = "https://api.example.com") -> HttpApi:
        return HttpApi(base, transport=httpx.MockTransport(self), max_retries=1, name="test")


NOW = utcnow()
ISO = lambda delta_days: (NOW - timedelta(days=delta_days)).strftime("%Y-%m-%dT%H:%M:%S.000+0000")  # noqa: E731


# --- Jira ---------------------------------------------------------------------------------


def _jira_issue(key, status, category, **fields):
    return {"id": key.split("-")[1], "key": key, "fields": {
        "summary": f"Issue {key}", "status": {"name": status, "statusCategory": {"key": category}},
        "issuetype": {"name": fields.pop("type", "Story")}, "created": ISO(10), "updated": ISO(1),
        "statuscategorychangedate": ISO(2), **fields}}


async def test_jira_reads_pages_sprints_and_flags() -> None:
    sprint = {"id": 7, "name": "Sprint 7", "state": "active", "goal": "Payments", "startDate": ISO(5), "endDate": ISO(-9)}
    page1 = {"issues": [
        _jira_issue("PAY-1", "In Progress", "indeterminate", customfield_10020=[sprint], customfield_10016=5,
                    assignee={"displayName": "Alice Kim"}, priority={"name": "Highest"}),
        _jira_issue("PAY-2", "Code Review", "indeterminate", customfield_10020=[sprint]),
    ], "nextPageToken": "t2", "isLast": False}
    page2 = {"issues": [
        _jira_issue("PAY-3", "In Progress", "indeterminate", customfield_10021=[{"value": "Impediment"}]),
        _jira_issue("PAY-4", "Done", "done", resolutiondate=ISO(1), type="Bug",
                    description={"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Fixed"}]}]}),
    ], "isLast": True}
    router = Router({("POST", "/search/jql"): lambda req, body: page2 if body.get("nextPageToken") else page1})
    jira = JiraTracker(router.api(), base_url="https://acme.atlassian.net", project_key="PAY")

    items = {i.key: i for i in await jira.list_items()}
    assert items["PAY-1"].state is ItemState.IN_PROGRESS and items["PAY-1"].points == 5
    assert items["PAY-1"].priority is Priority.CRITICAL and items["PAY-1"].sprint_id == "7"
    assert items["PAY-2"].state is ItemState.IN_REVIEW  # status name beats the generic category
    assert items["PAY-3"].state is ItemState.BLOCKED  # Jira "flagged" = impediment
    assert items["PAY-4"].state is ItemState.DONE and items["PAY-4"].type is ItemType.BUG
    assert items["PAY-4"].description == "Fixed"  # ADF -> text
    assert items["PAY-1"].url == "https://acme.atlassian.net/browse/PAY-1"
    sprints = await jira.list_sprints()
    assert [(s.id, s.state, s.goal) for s in sprints] == [("7", "active", "Payments")]


async def test_jira_transitions_by_status_or_category() -> None:
    transitions = {"transitions": [{"id": "11", "name": "Start", "to": {"name": "In Progress"}},
                                   {"id": "31", "name": "Finish", "to": {"name": "Done"}}]}
    router = Router({
        ("GET", "/transitions"): transitions,
        ("POST", "/transitions"): {},
        ("GET", "/issue/PAY-1"): _jira_issue("PAY-1", "Done", "done"),
    })
    jira = JiraTracker(router.api(), base_url="https://acme.atlassian.net", project_key="PAY")
    item = await jira.update_item("PAY-1", WorkItemUpdate(status="completed"))
    assert item.state is ItemState.DONE
    assert ("POST", "/rest/api/3/issue/PAY-1/transitions", {"transition": {"id": "31"}}) in router.calls
    with pytest.raises(NotSupported, match="available: Done, In Progress"):
        await jira.update_item("PAY-1", WorkItemUpdate(status="Blocked"))


# --- Linear -------------------------------------------------------------------------------


async def test_linear_maps_state_types_cycles_and_labels() -> None:
    def gql(_req, body):
        query = body["query"]
        if "teams(" in query:
            return {"data": {"teams": {"nodes": [{"id": "t1", "activeCycle": {"id": "c2"},
                    "states": {"nodes": [{"id": "s-todo", "name": "Todo", "type": "unstarted"},
                                         {"id": "s-done", "name": "Done", "type": "completed"}]},
                    "cycles": {"nodes": [{"id": "c1", "number": 1, "startsAt": ISO(20), "endsAt": ISO(6), "completedAt": ISO(6)},
                                         {"id": "c2", "number": 2, "startsAt": ISO(6), "endsAt": ISO(-8)}]}}]}}}
        if "issueUpdate" in query:
            return {"data": {"issueUpdate": {"success": True, "issue": {"id": "i1", "identifier": "ENG-1", "title": "Cache",
                    "state": {"name": "Done", "type": "completed"}}}}}
        if "issue(id:" in query:
            return {"data": {"issue": {"id": "i1", "identifier": "ENG-1", "title": "Cache",
                    "state": {"name": "In Review", "type": "started"}}}}
        return {"data": {"issues": {"nodes": [
            {"id": "i1", "identifier": "ENG-1", "title": "Cache", "state": {"name": "In Review", "type": "started"},
             "priority": 1, "estimate": 3, "cycle": {"id": "c2"}, "labels": {"nodes": [{"name": "Feature"}]}},
            {"id": "i2", "identifier": "ENG-2", "title": "Crash", "state": {"name": "In Progress", "type": "started"},
             "labels": {"nodes": [{"name": "Bug"}, {"name": "Blocked"}]}},
        ], "pageInfo": {"hasNextPage": False}}}}

    router = Router({("POST", ""): gql})
    linear = LinearTracker(router.api("https://api.linear.app/graphql"), team_key="ENG")
    items = {i.key: i for i in await linear.list_items()}
    assert items["ENG-1"].state is ItemState.IN_REVIEW and items["ENG-1"].priority is Priority.CRITICAL
    assert items["ENG-1"].type is ItemType.STORY
    assert items["ENG-2"].state is ItemState.BLOCKED and items["ENG-2"].type is ItemType.BUG
    sprints = {s.id: s.state for s in await linear.list_sprints()}
    assert sprints == {"c1": "closed", "c2": "active"}
    updated = await linear.update_item("i1", WorkItemUpdate(status="finished"))
    assert updated.state is ItemState.DONE
    assert router.calls[-1][2]["variables"]["input"]["stateId"] == "s-done"


async def test_linear_surfaces_graphql_errors() -> None:
    router = Router({("POST", ""): {"errors": [{"message": "Authentication required"}]}})
    with pytest.raises(IntegrationError, match="Authentication required"):
        await LinearTracker(router.api(), team_key="ENG").list_items()


# --- GitHub -------------------------------------------------------------------------------


async def test_github_labels_milestones_and_updates() -> None:
    issues_open = [
        {"number": 4, "title": "Checkout", "state": "open", "labels": [{"name": "In Progress"}, {"name": "points: 5"},
         {"name": "priority: high"}, {"name": "enhancement"}], "assignees": [{"login": "alicek"}],
         "milestone": {"number": 2}, "created_at": ISO(5), "updated_at": ISO(1)},
        {"number": 5, "title": "PR, not an issue", "state": "open", "labels": [], "pull_request": {}},
    ]
    issues_closed = [{"number": 3, "title": "Login", "state": "closed", "labels": [{"name": "bug"}], "closed_at": ISO(2)}]
    milestones = [{"number": 2, "title": "Sprint 2", "state": "open", "due_on": ISO(-7), "description": "Checkout"},
                  {"number": 1, "title": "Sprint 1", "state": "closed", "due_on": ISO(7)}]

    def patch(_req, body):
        return {**issues_open[0], "labels": [{"name": n} for n in body["labels"]], "state": body.get("state", "open")}

    router = Router({
        ("GET", "/milestones"): milestones,
        ("GET", "/issues/4"): issues_open[0],
        ("GET", "state=open"): issues_open,
        ("GET", "state=closed"): issues_closed,
        ("PATCH", "/issues/4"): patch,
    })
    github = GitHubTracker(router.api("https://api.github.com"), repo="acme/shop")
    items = {i.key: i for i in await github.list_items()}
    assert set(items) == {"#4", "#3"}  # pull requests are skipped
    four = items["#4"]
    assert (four.state, four.points, four.priority, four.type, four.assignee, four.sprint_id) == (
        ItemState.IN_PROGRESS, 5.0, Priority.HIGH, ItemType.STORY, "alicek", "2")
    assert items["#3"].state is ItemState.DONE and items["#3"].type is ItemType.BUG
    assert {s.name: s.state for s in await github.list_sprints()} == {"Sprint 2": "active", "Sprint 1": "closed"}

    moved = await github.update_item("#4", WorkItemUpdate(status="blocked", points=8))
    sent = router.calls[-1][2]
    assert "In Progress" not in sent["labels"] and "blocked" in sent["labels"] and "points: 8" in sent["labels"]
    assert moved.state is ItemState.BLOCKED and moved.points == 8


# --- Azure Boards ---------------------------------------------------------------------------


async def test_azure_boards_wiql_iterations_and_patch() -> None:
    work_items = {"value": [
        {"id": 12, "fields": {"System.Title": "Login", "System.State": "Active", "System.WorkItemType": "User Story",
                              "System.AssignedTo": {"displayName": "Chen Wei"}, "Microsoft.VSTS.Scheduling.StoryPoints": 3,
                              "Microsoft.VSTS.Common.Priority": 1, "System.IterationPath": "Shop\\Sprint 4",
                              "System.Description": "<div>Users <b>sign in</b></div>"}},
        {"id": 13, "fields": {"System.Title": "Bug", "System.State": "Committed", "System.WorkItemType": "Bug",
                              "System.Tags": "Blocked; backend"}},
    ]}
    states = {"value": [{"name": "New", "category": "Proposed"}, {"name": "Active", "category": "InProgress"},
                        {"name": "Closed", "category": "Completed"}]}
    router = Router({
        ("POST", "/_apis/wit/wiql"): {"workItems": [{"id": 12}, {"id": 13}]},
        ("GET", "/_apis/wit/workitems?ids="): work_items,
        ("GET", "/teamsettings/iterations"): {"value": [{"name": "Sprint 4", "path": "Shop\\Sprint 4",
                                                         "attributes": {"timeFrame": "current", "startDate": ISO(3), "finishDate": ISO(-11)}}]},
        ("GET", "/workitemtypes/"): states,
        ("GET", "/_apis/wit/workitems/12"): work_items["value"][0],
        ("PATCH", "/_apis/wit/workitems/12"): {**work_items["value"][0], "fields": {**work_items["value"][0]["fields"], "System.State": "Closed"}},
    })
    azure = AzureBoardsTracker(router.api("https://dev.azure.com/acme"), org_url="https://dev.azure.com/acme", project="Shop")
    items = {i.key: i for i in await azure.list_items()}
    assert items["12"].state is ItemState.IN_PROGRESS and items["12"].type is ItemType.STORY
    assert items["12"].priority is Priority.CRITICAL and items["12"].description == "Users sign in"
    assert items["13"].state is ItemState.BLOCKED
    sprint = (await azure.list_sprints())[0]
    assert sprint.state == "active" and sprint.id == items["12"].sprint_id

    done = await azure.update_item("12", WorkItemUpdate(status="done"))
    assert done.state is ItemState.DONE
    method, _path, ops = router.calls[-1]
    assert method == "PATCH" and {"op": "add", "path": "/fields/System.State", "value": "Closed"} in ops


# --- Custom DevOps API (v3 backend) ---------------------------------------------------------


async def test_devops_api_is_read_defensively() -> None:
    resources = {
        "stories": [{"_id": "s1", "name": "Checkout", "status": "In Progress", "assignee": {"name": "Bob"}, "sprint": {"id": "sp1"}}],
        "tasks": [{"id": "t1", "title": "Wire PSP", "status": "blocked", "storyPoints": 3, "storyId": "s1"}],
        "sprints": [{"id": "sp1", "name": "Sprint 9", "status": "Active", "goal": "Pay"}],
    }
    router = Router({
        ("GET", "/bot/resources"): resources,
        ("PUT", "/devops/nodes/task/t1"): {"data": {"id": "t1", "title": "Wire PSP", "status": "done"}},
    })
    devops = DevOpsTracker(router.api())
    items = {i.id: i for i in await devops.list_items()}
    assert items["s1"].assignee == "Bob" and items["s1"].sprint_id == "sp1" and items["s1"].type is ItemType.STORY
    assert items["t1"].state is ItemState.BLOCKED and items["t1"].parent_id == "s1"
    assert (await devops.list_sprints())[0].state == "active"
    assert (await devops.update_item("t1", WorkItemUpdate(status="done"))).state is ItemState.DONE


async def test_http_errors_are_friendly() -> None:
    router = Router({("GET", "/bot/resources"): httpx.Response(401, json={"message": "bad key"})})
    with pytest.raises(IntegrationError) as exc:
        await DevOpsTracker(router.api()).list_items()
    assert "401" in str(exc.value) or "auth" in str(exc.value).lower()
