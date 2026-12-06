"""Governed Claude on AWS Bedrock MCP server and RAG evaluation framework."""

from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.exceptions import (
    BedrockAPIError,
    BedrockBudgetError,
    BedrockConfigError,
    BedrockEvalError,
    BedrockGuardrailError,
    BedrockMCPError,
    BedrockValidationError,
)

__all__ = [
    "BedrockAPIError",
    "BedrockBudgetError",
    "BedrockConfigError",
    "BedrockEvalError",
    "BedrockGuardrailError",
    "BedrockMCPError",
    "BedrockValidationError",
    "Settings",
    "__version__",
]

__version__ = "1.0.0"
