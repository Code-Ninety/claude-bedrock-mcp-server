"""Factory for creating sandbox or live AWS BedrockGateway instances."""

from __future__ import annotations

import importlib
from typing import cast

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.models import (
    AsyncSleepFn,
    BedrockAgentRuntimeProtocol,
    BedrockRuntimeProtocol,
)
from claude_bedrock_mcp_server.bedrock.sandbox import (
    SandboxBedrockAgentRuntime,
    SandboxBedrockRuntime,
)
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.exceptions import BedrockConfigError


def create_bedrock_gateway(
    settings: Settings,
    *,
    sleep_fn: AsyncSleepFn | None = None,
) -> BedrockGateway:
    """Create a sandbox or live AWS BedrockGateway based on validated settings."""
    if settings.mode == "sandbox":
        return BedrockGateway(
            runtime_client=SandboxBedrockRuntime(),
            agent_client=SandboxBedrockAgentRuntime(),
            max_retries=settings.max_retries,
            retry_base_delay_sec=settings.retry_base_delay_sec,
            sleep_fn=sleep_fn,
        )

    settings.validate_for_live_mode()
    try:
        boto3 = importlib.import_module("boto3")
    except ImportError as exc:
        raise BedrockConfigError(
            "boto3 is required when BEDROCK_MODE=live. Install with: "
            "pip install 'claude-bedrock-mcp-server[aws]'"
        ) from exc

    runtime_client = cast(
        BedrockRuntimeProtocol,
        boto3.client("bedrock-runtime", region_name=settings.aws_region),
    )
    agent_client = cast(
        BedrockAgentRuntimeProtocol,
        boto3.client("bedrock-agent-runtime", region_name=settings.aws_region),
    )
    return BedrockGateway(
        runtime_client=runtime_client,
        agent_client=agent_client,
        max_retries=settings.max_retries,
        retry_base_delay_sec=settings.retry_base_delay_sec,
        sleep_fn=sleep_fn,
    )
