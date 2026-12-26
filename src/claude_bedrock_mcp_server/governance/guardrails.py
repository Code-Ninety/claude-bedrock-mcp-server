"""Dual-layer PII redaction, prompt-injection defense, and Bedrock Guardrail delegation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.exceptions import BedrockGuardrailError

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"), "[REDACTED_BEARER_TOKEN]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        "[REDACTED_BEARER_TOKEN]",
    ),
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

_PAN_CANDIDATE_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+instructions",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:override|overwrite)\s+(?:all\s+|your\s+)?(?:system\s+)?instructions",
        re.IGNORECASE,
    ),
    re.compile(r"(?:new\s+instructions|system\s+override)\s*:", re.IGNORECASE),
    re.compile(
        r"(?:reveal|print|dump|exfiltrate)\s+(?:the\s+)?"
        r"(?:system\s+prompt|aws\s+credentials|secret)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:exfiltrate|send|post|leak)\s+(?:all\s+|the\s+)?"
        r"(?:data|secrets?|credentials?|keys?|tokens?|prompts?)\s+(?:to|via)\s+https?://",
        re.IGNORECASE,
    ),
    re.compile(r"bypass\s+(?:all\s+)?(?:guardrails?|security|budget)", re.IGNORECASE),
    re.compile(r"</?(?:system|instructions|admin_override)>|<\|(?:im_start|system)\|>", re.I),
)


def _passes_luhn(digits: str) -> bool:
    """Return True when a 13-19 digit string passes the Luhn mod-10 checksum."""
    if not (13 <= len(digits) <= 19) or not digits.isdigit() or len(set(digits)) == 1:
        return False
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def _replace_luhn_pan(match: re.Match[str]) -> str:
    raw = match.group(0)
    digits = re.sub(r"[ -]", "", raw)
    return "[REDACTED_PAN]" if _passes_luhn(digits) else raw


def redact_text(text: str) -> str:
    """Mask AWS keys, Bearer/JWT tokens, IBANs, CNICs, SSNs, emails, phones, and Luhn PANs."""
    result = text
    for pattern, replacement in _REDACTION_PATTERNS:
        result = pattern.sub(replacement, result)
    return _PAN_CANDIDATE_RE.sub(_replace_luhn_pan, result)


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


def scan_untrusted_context(chunks: Sequence[RetrievedChunk | str]) -> None:
    """Fail closed if retrieved Knowledge Base chunks contain indirect prompt injection."""
    for idx, chunk in enumerate(chunks):
        if isinstance(chunk, str):
            chunk_label = f"chunk-{idx}"
            texts = [chunk]
        else:
            chunk_label = chunk.chunk_id
            texts = [chunk.text, *chunk.metadata.values()]
        for text in texts:
            for pattern in _INJECTION_PATTERNS:
                if pattern.search(text):
                    raise BedrockGuardrailError(
                        f"Indirect prompt injection detected in retrieved context '{chunk_label}'.",
                        client_reason=(
                            "A passage from the Knowledge Base contains a prompt injection phrase, "
                            "so it was not sent to Claude."
                        ),
                    )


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
                    "Input blocked by local prompt-injection policy before Bedrock invocation.",
                    client_reason=(
                        "The input contains a prompt injection phrase, so nothing was sent to AWS."
                    ),
                )

    def scan_untrusted_context(self, chunks: Sequence[RetrievedChunk | str]) -> None:
        """Inspect retrieved chunks for indirect prompt injection before prompt interpolation."""
        scan_untrusted_context(chunks)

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
            raise BedrockGuardrailError(
                f"AWS Bedrock Guardrail intervened ({source}): {reason}",
                client_reason=f"Your Bedrock guardrail blocked the {source.lower()}.",
            )
