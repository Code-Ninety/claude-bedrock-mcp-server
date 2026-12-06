"""Explicit domain exception hierarchy for the Bedrock MCP server."""

from __future__ import annotations

from decimal import Decimal


class BedrockMCPError(Exception):
    """Base error for all governed Claude on AWS Bedrock MCP failures."""

    def __init__(self, message: str, *, code: str = "bedrock_mcp_error") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BedrockConfigError(BedrockMCPError):
    """Raised when live-mode AWS settings or placeholder secrets fail validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="configuration_error")


class BedrockValidationError(BedrockMCPError):
    """Raised when tool parameters, model IDs, or pagination cursors are invalid."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="validation_error")


class BedrockBudgetError(BedrockMCPError):
    """Raised when a call would exceed the configured Decimal USD session budget."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="budget_exceeded")


class BedrockGuardrailError(BedrockMCPError):
    """Raised when local policy checks or AWS Bedrock Guardrails block content."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="guardrail_blocked")


class BedrockAPIError(BedrockMCPError):
    """Raised when AWS Bedrock API calls fail or exhaust retry attempts."""

    def __init__(self, message: str, *, aws_error_code: str | None = None) -> None:
        super().__init__(message, code="bedrock_api_error")
        self.aws_error_code = aws_error_code


class BedrockEvalError(BedrockMCPError):
    """Raised when a RAG evaluation dataset or threshold check fails."""

    def __init__(self, message: str, *, cost_usd: Decimal | None = None) -> None:
        super().__init__(message, code="evaluation_error")
        self.cost_usd = cost_usd
