"""Explicit domain exception hierarchy for the Bedrock MCP server.

Every error has two texts. `message` is the full one, for the audit line on the server.
`client_reason` is the one an MCP client may see. It must never hold prompt or passage text,
keys, ARNs or account numbers, so text from AWS or from the caller does not go into it.
"""

from __future__ import annotations

import re
from decimal import Decimal

_AWS_CODE_RE = re.compile(r"[A-Za-z]{1,60}")

# What to do about the errors of Converse, Retrieve and ApplyGuardrail, by AWS error code.
_CREDENTIALS_REASON = "AWS did not accept the server's credentials. Check or renew them."
_NETWORK_REASON = "The server could not reach AWS. Check the network and AWS_REGION."
_TIMEOUT_REASON = "The answer took too long. Try a shorter prompt or a lower max_tokens."
_AWS_REASONS: dict[str, str] = {
    "AccessDeniedException": (
        "AWS refused access. Check the IAM permissions of the server and its access to the model."
    ),
    "ConnectTimeoutError": _NETWORK_REASON,
    "EndpointConnectionError": _NETWORK_REASON,
    "ExpiredTokenException": _CREDENTIALS_REASON,
    "ModelTimeoutException": _TIMEOUT_REASON,
    "NoCredentialsError": "The server has no AWS credentials.",
    "ReadTimeoutError": _TIMEOUT_REASON,
    "ResourceNotFoundException": (
        "AWS did not find the model, Knowledge Base or guardrail. "
        "Check the IDs and the region, and that AWS still offers the model."
    ),
    "ServiceUnavailableException": "Amazon Bedrock is not available right now. Try again later.",
    "ThrottlingException": "AWS is limiting the number of calls or tokens. Try again later.",
    "UnrecognizedClientException": _CREDENTIALS_REASON,
    "ValidationException": (
        "AWS did not accept the request. Check the model ID and that your region offers it."
    ),
}


class BedrockMCPError(Exception):
    """Base error for all governed Claude on AWS Bedrock MCP failures."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "bedrock_mcp_error",
        client_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.client_reason = client_reason or "The call failed. The server's audit line says why."


class BedrockConfigError(BedrockMCPError):
    """Raised when live-mode AWS settings or placeholder secrets fail validation."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="configuration_error",
            client_reason="The server's settings are not valid. Its log says which one.",
        )


class BedrockValidationError(BedrockMCPError):
    """Raised when tool parameters, model IDs, or pagination cursors are invalid.

    The client sees `message`. If it holds a value from the caller, pass `client_reason`.
    """

    def __init__(self, message: str, *, client_reason: str | None = None) -> None:
        super().__init__(message, code="validation_error", client_reason=client_reason or message)


class BedrockBudgetError(BedrockMCPError):
    """Raised when a call would exceed the configured Decimal USD session budget.

    The client sees `message`, which holds amounts only.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, code="budget_exceeded", client_reason=message)


class BedrockGuardrailError(BedrockMCPError):
    """Raised when local policy checks or AWS Bedrock Guardrails block content."""

    def __init__(self, message: str, *, client_reason: str | None = None) -> None:
        super().__init__(
            message,
            code="guardrail_blocked",
            client_reason=client_reason
            or "Your Bedrock guardrail blocked the prompt or the answer.",
        )


class BedrockAPIError(BedrockMCPError):
    """Raised when AWS Bedrock API calls fail or exhaust retry attempts."""

    def __init__(self, message: str, *, aws_error_code: str | None = None) -> None:
        reason = _AWS_REASONS.get(aws_error_code or "", "The call to Amazon Bedrock failed.")
        if aws_error_code and _AWS_CODE_RE.fullmatch(aws_error_code):
            reason = f"{reason} ({aws_error_code})"
        super().__init__(message, code="bedrock_api_error", client_reason=reason)
        self.aws_error_code = aws_error_code


class BedrockEvalError(BedrockMCPError):
    """Raised when a RAG evaluation dataset or threshold check fails."""

    def __init__(self, message: str, *, cost_usd: Decimal | None = None) -> None:
        super().__init__(
            message,
            code="evaluation_error",
            client_reason="The answer did not pass its citation score, so it was held back.",
        )
        self.cost_usd = cost_usd
