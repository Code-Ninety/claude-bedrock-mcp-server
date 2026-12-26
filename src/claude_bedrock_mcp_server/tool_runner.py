"""Runs an MCP tool and tells the client why a call was refused."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from claude_bedrock_mcp_server.exceptions import BedrockMCPError
from claude_bedrock_mcp_server.runtime import ServerDependencies, run_governed


async def run_tool(
    deps: ServerDependencies,
    *,
    tool_name: str,
    params: dict[str, Any],
    model_id: str | None,
    action_fn: Callable[[], Awaitable[tuple[dict[str, Any], Decimal]]],
) -> dict[str, Any]:
    """Run a governed tool call.

    The MCP library hides every error except ToolError behind "Error executing tool", so an
    expected refusal is raised again as ToolError with the text that is safe for the client.
    """
    try:
        return await run_governed(
            deps, tool_name=tool_name, params=params, model_id=model_id, action_fn=action_fn
        )
    except BedrockMCPError as exc:
        raise ToolError(exc.client_reason) from exc
