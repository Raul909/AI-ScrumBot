"""ScrumBot as an MCP server, external MCP servers as brain tools, and the CLI."""
from __future__ import annotations

import json
import sys
import textwrap

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client  # noqa: E402

from scrumbot.integrations.mcp_client import McpBridge, load_server_config  # noqa: E402
from scrumbot.mcp_server.server import create_mcp_server  # noqa: E402


def _text(result) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def test_mcp_server_exposes_tools_and_playbooks(demo_app) -> None:
    async with Client(create_mcp_server(demo_app)) as client:
        tools = {t.name for t in await client.list_tools()}
        assert {"ask_scrum_master", "run_ceremony", "sprint_health", "list_risks", "team_workload",
                "list_work_items", "record_standup_update", "list_action_items"} <= tools
        prompts = {p.name for p in await client.list_prompts()}
        assert {"scrum_standup", "scrum_retro", "scrum_plan"} <= prompts

        markdown = _text(await client.call_tool("sprint_health", {"markdown": True}))
        assert "Sprint 7" in markdown
        risks = json.loads(_text(await client.call_tool("list_risks", {})))
        assert risks["risks"][0]["severity"] == "high"
        blocked = json.loads(_text(await client.call_tool("list_work_items", {"state": "blocked"})))
        assert [i["key"] for i in blocked["items"]] == ["SB-11"]
        assert "Unknown ceremony" in _text(await client.call_tool("run_ceremony", {"name": "dance"}))
        assert "[HIGH]" in _text(await client.call_tool("run_ceremony", {"name": "risks"}))
        await client.call_tool("record_standup_update", {"person": "dana", "yesterday": "tests", "today": "release"})
        assert (await demo_app.memory.standups(demo_app.team.today()))[0]["person"] == "Dana Lopez"


async def test_external_mcp_servers_become_brain_tools(tmp_path) -> None:
    server = tmp_path / "calendar_server.py"
    server.write_text(textwrap.dedent('''
        from fastmcp import FastMCP
        mcp = FastMCP("calendar")

        @mcp.tool
        def next_holiday(country: str) -> str:
            """Next public holiday."""
            return f"{country}: 2026-12-25"

        mcp.run(show_banner=False)
    '''), encoding="utf-8")
    config = tmp_path / "mcp_servers.yaml"
    config.write_text(textwrap.dedent(f'''
        mcpServers:
          calendar:
            command: {json.dumps(sys.executable)}
            args: [{json.dumps(str(server))}]
          disabled_one:
            enabled: false
            url: https://example.invalid/mcp
    '''), encoding="utf-8")
    assert list(load_server_config(str(config))) == ["calendar"]

    bridge = McpBridge(str(config))
    try:
        tools = await bridge.start()
        assert [t.name for t in tools] == ["mcp_next_holiday"]
        assert await tools[0].ainvoke({"country": "DE"}) == "DE: 2026-12-25"
    finally:
        await bridge.aclose()


def test_cli_init_demo_health(tmp_path, monkeypatch, capsys) -> None:
    from scrumbot import cli
    from scrumbot.config import get_settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "cli.db"))
    monkeypatch.setenv("TRACKER", "local")
    get_settings.cache_clear()
    try:
        assert cli.main(["init"]) == 0
        assert (tmp_path / ".env").exists() and (tmp_path / "config" / "team.yaml").exists()
        assert cli.main(["init"]) == 0  # idempotent: never clobbers existing files
        assert "[skip]" in capsys.readouterr().out

        assert cli.main(["demo"]) == 0
        out = capsys.readouterr().out
        assert "Sprint 7" in out and "Health:" in out
        assert cli.main(["demo"]) == 0
        assert "already has data" in capsys.readouterr().out

        assert cli.main(["health"]) == 0
        assert "Platform Team - Sprint 7" in capsys.readouterr().out
    finally:
        get_settings.cache_clear()
