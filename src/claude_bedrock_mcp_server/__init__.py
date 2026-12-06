"""Governed Claude on AWS Bedrock MCP server and RAG evaluation framework."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version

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

try:
    __version__ = _pkg_version("claude-bedrock-mcp-server")
except PackageNotFoundError:
    __version__ = "1.1.0"
