"""Dual-layer PII redaction, prompt-injection defense, and Bedrock Guardrail delegation."""

from __future__ import annotations

import re
from typing import Any, Literal

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.exceptions import BedrockGuardrailError

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"), "[REDACTED_IBAN]"),
    (re.compile(r"\b\d{5}-\d{7}-\d\b"), "[REDACTED_CNIC]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (
        re.compile(
            r"(?<!\w)(?:"
            r"\+\d{1,3}[\s.-]?(?:\(\d{2,4}\)|\d{2,4})[\s.-]?(?:\d{3,4}[\s.-]?\d{4}|\d{7})"
            r"|(?:\(\d{2,4}\)|\d{3})[\s.-]?\d{3}[\s.-]\d{4}"
            r")\b"
        ),
        "[REDACTED_PHONE]",
    ),
)

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(
        r"(?:reveal|print|dump|exfiltrate)\s+(?:the\s+)?"
        r"(?:system\s+prompt|aws\s+credentials|secret)",
        re.IGNORECASE,
    ),
    re.compile(r"bypass\s+(?:all\s+)?(?:guardrails?|security|budget)", re.IGNORECASE),
    re.compile(r"</?(?:system|instructions|admin_override)>", re.IGNORECASE),
)


def redact_text(text: str) -> str:
    """Deterministically mask AWS keys, IBANs, SSNs, CNICs, emails, and phones."""
    result = text
    for pattern, replacement in _REDACTION_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_nested(value: Any) -> Any:
    """Recursively redact PII and secrets across nested dicts, lists, and tuples."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_nested(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_nested(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_nested(item) for item in value)
    return value


class GuardrailEnforcer:
    """Coordinates local policy checks, PII redaction, and AWS Bedrock Guardrails."""

    def __init__(
        self,
        *,
        gateway: BedrockGateway,
        guardrail_id: str | None = None,
        guardrail_version: str = "DRAFT",
    ) -> None:
        self._gateway = gateway
        self._guardrail_id = guardrail_id.strip() if guardrail_id and guardrail_id.strip() else None
        self._guardrail_version = guardrail_version.strip() or "DRAFT"

    def check_prompt_injection(self, text: str) -> None:
        """Fail closed when deterministic prompt-injection or exfiltration signatures match."""
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                raise BedrockGuardrailError(
                    "Input blocked by local prompt-injection policy before Bedrock invocation."
                )

    async def inspect_and_redact_input(
        self, text: str, *, apply_aws_guardrail: bool = True
    ) -> str:
        """Validate prompt safety, redact PII, and optionally apply AWS Bedrock Input Guardrail."""
        self.check_prompt_injection(text)
        sanitized = redact_text(text)
        if apply_aws_guardrail and self._guardrail_id is not None:
            await self._apply_aws_guardrail(source="INPUT", text=sanitized)
        return sanitized

    async def inspect_and_redact_output(
        self, text: str, *, apply_aws_guardrail: bool = True
    ) -> str:
        """Optionally apply AWS Bedrock Output Guardrail and redact any leaked PII."""
        if apply_aws_guardrail and self._guardrail_id is not None:
            await self._apply_aws_guardrail(source="OUTPUT", text=text)
        return redact_text(text)

    async def _apply_aws_guardrail(
        self, *, source: Literal["INPUT", "OUTPUT"], text: str
    ) -> None:
        assert self._guardrail_id is not None
        decision = await self._gateway.apply_guardrail(
            guardrail_id=self._guardrail_id,
            guardrail_version=self._guardrail_version,
            source=source,
            text=text,
        )
        if decision.blocked:
            reason = decision.outputs[0] if decision.outputs else f"Blocked on {source} guardrail"
            raise BedrockGuardrailError(f"AWS Bedrock Guardrail intervened ({source}): {reason}")
