"""Bring-your-own tools: connect any MCP server to the brain.

``config/mcp_servers.yaml`` uses the same ``mcpServers`` shape as Claude
Desktop, Cursor and most MCP clients, so existing configs can be pasted in.
Every enabled server's tools become agent tools (Notion, Confluence, GitHub,
Sentry, Google Calendar, your own internal servers...). ``${VAR}`` references are
expanded from the environment. Failures are logged and skipped -- a broken
server never stops the bot. Requires ``scrumbot[mcp]``.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from langchain_core.tools import BaseTool, StructuredTool

from scrumbot.team import expand_env

logger = logging.getLogger(__name__)

_NAME = re.compile(r"[^a-zA-Z0-9_-]")


def load_server_config(path: str) -> Dict[str, Dict[str, Any]]:
    """Return enabled servers from an ``mcpServers`` YAML/JSON file."""
    file = Path(path)
    if not file.exists():
        return {}
    raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    servers = raw.get("mcpServers") or {}
    enabled: Dict[str, Dict[str, Any]] = {}
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        cfg = dict(cfg)
        if not cfg.pop("enabled", True):
            continue
        enabled[name] = expand_env(cfg)
    return enabled


def _result_text(result: Any) -> str:
    blocks = getattr(result, "content", None) or []
    text = "\n".join(getattr(b, "text", "") for b in blocks if getattr(b, "text", None))
    if not text and getattr(result, "data", None) is not None:
        text = str(result.data)
    return text[:8000] or "(no content)"


class McpBridge:
    def __init__(self, config_path: str) -> None:
        self.config_path = config_path
        self._client: Any = None
        self.servers: List[str] = []

    async def start(self) -> List[BaseTool]:
        servers = load_server_config(self.config_path)
        if not servers:
            return []
        try:
            from fastmcp import Client
        except ImportError:
            logger.warning("MCP servers configured but fastmcp is missing: pip install 'scrumbot[mcp]'")
            return []
        try:
            client = Client({"mcpServers": servers})
            await client.__aenter__()
            listed = await client.list_tools()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not connect to MCP servers %s: %s", list(servers), exc)
            return []
        self._client = client
        self.servers = list(servers)
        tools = [self._wrap(t) for t in listed]
        logger.info("Loaded %d tool(s) from MCP server(s): %s", len(tools), ", ".join(self.servers))
        return tools

    def _wrap(self, mcp_tool: Any) -> BaseTool:
        remote_name = mcp_tool.name
        client = self._client

        async def call(**kwargs: Any) -> Any:
            try:
                result = await client.call_tool(remote_name, kwargs, raise_on_error=False)
            except Exception as exc:  # noqa: BLE001
                return {"error": f"{remote_name}: {exc}"}
            text = _result_text(result)
            return {"error": text} if getattr(result, "is_error", False) else text

        # MCP SDK v2 renamed inputSchema -> input_schema; support both.
        schema: Optional[Dict[str, Any]] = getattr(mcp_tool, "input_schema", None)
        if schema is None:  # MCP SDK v1 name
            schema = getattr(mcp_tool, "inputSchema", None)
        schema = schema or {
            "type": "object",
            "properties": {},
        }
        return StructuredTool.from_function(
            coroutine=call,
            name=_NAME.sub("_", f"mcp_{remote_name}")[:64],
            description=(mcp_tool.description or f"MCP tool {remote_name}")[:1000],
            args_schema=schema,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                logger.debug("MCP client close failed", exc_info=True)
            self._client = None
