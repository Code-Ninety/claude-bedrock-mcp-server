"""Typed domain models and AWS Bedrock client protocols."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class RetrievedChunk:
    """Single retrieved chunk from an AWS Bedrock Knowledge Base."""

    chunk_id: str
    text: str
    score: Decimal
    source_uri: str
    metadata: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize chunk into JSON-safe dictionary with stringified Decimal score."""
        return {
            "chunk_id": self.chunk_id,
            "text": self.text,
            "score": str(self.score),
            "source_uri": self.source_uri,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class RetrieveResult:
    """Bounded paginated retrieval output from AWS Bedrock Knowledge Bases."""

    knowledge_base_id: str
    chunks: list[RetrievedChunk]
    pages_fetched: int
    truncated: bool


@dataclass(frozen=True)
class TokenUsage:
    """Exact token counts returned by Bedrock Converse."""

    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class ConverseResult:
    """Normalized response from Claude on AWS Bedrock Converse."""

    model_id: str
    text: str
    stop_reason: str
    usage: TokenUsage
    guardrail_action: str = "NONE"


@dataclass(frozen=True)
class GuardrailDecision:
    """Result from AWS Bedrock apply_guardrail evaluation."""

    action: Literal["NONE", "GUARDRAIL_INTERVENED"]
    blocked: bool
    outputs: list[str] = field(default_factory=list)
    assessments: list[dict[str, Any]] = field(default_factory=list)


class BedrockRuntimeProtocol(Protocol):
    """Protocol matching boto3 bedrock-runtime client methods used by this server."""

    def converse(
        self,
        *,
        modelId: str,
        messages: list[dict[str, Any]],
        inferenceConfig: dict[str, Any],
        system: list[dict[str, str]] | None = None,
        guardrailConfig: dict[str, str] | None = None,
    ) -> dict[str, Any]: ...

    def apply_guardrail(
        self,
        *,
        guardrailIdentifier: str,
        guardrailVersion: str,
        source: Literal["INPUT", "OUTPUT"],
        content: list[dict[str, Any]],
    ) -> dict[str, Any]: ...


class BedrockAgentRuntimeProtocol(Protocol):
    """Protocol matching boto3 bedrock-agent-runtime retrieve method."""

    def retrieve(
        self,
        *,
        knowledgeBaseId: str,
        retrievalQuery: dict[str, str],
        retrievalConfiguration: dict[str, Any],
        nextToken: str | None = None,
    ) -> dict[str, Any]: ...


AsyncSleepFn = Callable[[float], Awaitable[None]]
JitterFn = Callable[[], float]

RETRYABLE_AWS_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelTimeoutException",
        "InternalServerException",
    }
)


def extract_guardrail_reason(response: dict[str, Any], text: str) -> str:
    """Extract intervention details and trace from a Bedrock Converse response."""
    trace = response.get("trace")
    guardrail_trace = trace.get("guardrail") if isinstance(trace, dict) else None
    parts: list[str] = []
    if text:
        parts.append(text)
    if isinstance(guardrail_trace, dict):
        action_reason = guardrail_trace.get("actionReason")
        if isinstance(action_reason, str) and action_reason.strip():
            parts.append(f"actionReason={action_reason.strip()}")
        elif guardrail_trace:
            parts.append(f"trace={guardrail_trace}")
    detail = "; ".join(parts) if parts else "AWS Bedrock guardrail blocked request or response"
    return f"AWS Bedrock Converse stopped (guardrail_intervened): {detail}"


def extract_aws_error_code(exc: Exception) -> str | None:
    """Extract AWS error code from botocore ClientError or typed test exceptions."""
    code_attr = getattr(exc, "error_code", None)
    if isinstance(code_attr, str) and code_attr:
        return code_attr
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        err = response.get("Error")
        if isinstance(err, dict):
            code = err.get("Code")
            if isinstance(code, str):
                return code
    return None


def parse_retrieved_chunk(item: dict[str, Any], *, fallback_index: int) -> RetrievedChunk:
    """Parse an AWS Bedrock Knowledge Base retrievalResult item into RetrievedChunk."""
    content = item.get("content", {})
    text = str(content.get("text", "")) if isinstance(content, dict) else ""
    location = item.get("location", {})
    s3_loc = location.get("s3Location", {}) if isinstance(location, dict) else {}
    source_uri = str(s3_loc.get("uri", f"bedrock://kb/chunk-{fallback_index}"))
    raw_meta = item.get("metadata", {})
    metadata = (
        {str(k): str(v) for k, v in raw_meta.items()} if isinstance(raw_meta, dict) else {}
    )
    chunk_id = metadata.get("chunk_id") or f"CHUNK-{fallback_index:03d}"
    score = Decimal(str(item.get("score", "0.0"))).quantize(Decimal("0.0001"))
    return RetrievedChunk(
        chunk_id=chunk_id, text=text, score=score, source_uri=source_uri, metadata=metadata
    )
