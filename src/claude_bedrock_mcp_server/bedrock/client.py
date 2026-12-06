"""Governed AWS Bedrock gateway with bounded pagination and retry handling."""

from __future__ import annotations

import asyncio
import functools
import importlib
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal, cast

from claude_bedrock_mcp_server.bedrock.models import (
    AsyncSleepFn,
    BedrockAgentRuntimeProtocol,
    BedrockRuntimeProtocol,
    ConverseResult,
    GuardrailDecision,
    RetrievedChunk,
    RetrieveResult,
    TokenUsage,
)
from claude_bedrock_mcp_server.bedrock.sandbox import (
    SandboxBedrockAgentRuntime,
    SandboxBedrockRuntime,
)
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.exceptions import (
    BedrockAPIError,
    BedrockConfigError,
    BedrockValidationError,
)

_RETRYABLE_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelTimeoutException",
        "InternalServerException",
    }
)


def _extract_aws_error_code(exc: Exception) -> str | None:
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


class BedrockGateway:
    """Dependency-injected gateway over AWS Bedrock Runtime and Agent Runtime."""

    def __init__(
        self,
        *,
        runtime_client: BedrockRuntimeProtocol,
        agent_client: BedrockAgentRuntimeProtocol,
        max_retries: int = 3,
        retry_base_delay_sec: float = 0.5,
        sleep_fn: AsyncSleepFn | None = None,
    ) -> None:
        self._runtime = runtime_client
        self._agent = agent_client
        self._max_retries = max_retries
        self._retry_base_delay_sec = retry_base_delay_sec
        self._sleep = sleep_fn or asyncio.sleep

    async def retrieve_knowledge(
        self,
        *,
        knowledge_base_id: str,
        query: str,
        top_k: int = 5,
        max_pages: int = 10,
    ) -> RetrieveResult:
        """Retrieve Knowledge Base chunks with bounded nextToken pagination."""
        if not query.strip():
            raise BedrockValidationError("Knowledge base query must not be empty.")
        if top_k < 1 or top_k > 25:
            raise BedrockValidationError("top_k must be between 1 and 25.")
        if max_pages < 1 or max_pages > 50:
            raise BedrockValidationError("max_pages must be between 1 and 50.")

        chunks: list[RetrievedChunk] = []
        seen_tokens: set[str] = set()
        next_token: str | None = None
        pages_fetched = 0
        truncated = False

        while pages_fetched < max_pages:
            kwargs: dict[str, Any] = {
                "knowledgeBaseId": knowledge_base_id,
                "retrievalQuery": {"text": query},
                "retrievalConfiguration": {
                    "vectorSearchConfiguration": {"numberOfResults": top_k}
                },
            }
            if next_token is not None:
                kwargs["nextToken"] = next_token

            response = await self._call_with_retry(
                functools.partial(self._agent.retrieve, **kwargs)
            )
            pages_fetched += 1
            for idx, item in enumerate(response.get("retrievalResults", [])):
                chunks.append(self._parse_chunk(item, fallback_index=len(chunks) + idx + 1))

            candidate = response.get("nextToken")
            if not candidate:
                break
            if not isinstance(candidate, str) or candidate in seen_tokens:
                raise BedrockAPIError("Invalid or cyclic nextToken returned by Bedrock retrieve.")
            seen_tokens.add(candidate)
            next_token = candidate
            if pages_fetched >= max_pages:
                truncated = True
                break

        return RetrieveResult(
            knowledge_base_id=knowledge_base_id,
            chunks=chunks[:top_k] if len(chunks) > top_k and pages_fetched == 1 else chunks,
            pages_fetched=pages_fetched,
            truncated=truncated,
        )

    async def converse_claude(
        self,
        *,
        model_id: str,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.2,
        guardrail_id: str | None = None,
        guardrail_version: str = "DRAFT",
    ) -> ConverseResult:
        """Invoke Claude on AWS Bedrock Converse API with explicit payload contracts."""
        if not prompt.strip():
            raise BedrockValidationError("Prompt must not be empty.")

        kwargs: dict[str, Any] = {
            "modelId": model_id,
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        if system_prompt and system_prompt.strip():
            kwargs["system"] = [{"text": system_prompt.strip()}]
        if guardrail_id and guardrail_id.strip():
            kwargs["guardrailConfig"] = {
                "guardrailIdentifier": guardrail_id.strip(),
                "guardrailVersion": guardrail_version.strip(),
            }

        response = await self._call_with_retry(lambda: self._runtime.converse(**kwargs))
        content = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(
            str(block.get("text", "")) for block in content if isinstance(block, dict)
        ).strip()
        usage_raw = response.get("usage", {})
        usage = TokenUsage(
            input_tokens=int(usage_raw.get("inputTokens", 0)),
            output_tokens=int(usage_raw.get("outputTokens", 0)),
        )
        return ConverseResult(
            model_id=model_id,
            text=text,
            stop_reason=str(response.get("stopReason", "unknown")),
            usage=usage,
            guardrail_action="APPLIED" if guardrail_id else "NONE",
        )

    async def apply_guardrail(
        self,
        *,
        guardrail_id: str,
        guardrail_version: str,
        source: Literal["INPUT", "OUTPUT"],
        text: str,
    ) -> GuardrailDecision:
        """Invoke AWS Bedrock Guardrails apply_guardrail endpoint."""
        response = await self._call_with_retry(
            lambda: self._runtime.apply_guardrail(
                guardrailIdentifier=guardrail_id,
                guardrailVersion=guardrail_version,
                source=source,
                content=[{"text": {"text": text}}],
            )
        )
        action = str(response.get("action", "NONE"))
        normalized: Literal["NONE", "GUARDRAIL_INTERVENED"] = (
            "GUARDRAIL_INTERVENED" if action == "GUARDRAIL_INTERVENED" else "NONE"
        )
        outputs = [
            str(o.get("text", ""))
            for o in response.get("outputs", [])
            if isinstance(o, dict) and o.get("text")
        ]
        assessments = [a for a in response.get("assessments", []) if isinstance(a, dict)]
        return GuardrailDecision(
            action=normalized,
            blocked=(normalized == "GUARDRAIL_INTERVENED"),
            outputs=outputs,
            assessments=assessments,
        )

    async def aclose(self) -> None:
        """Close underlying runtime clients if they expose close hooks."""
        for client in (self._runtime, self._agent):
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                close_fn()

    async def _call_with_retry(self, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        for attempt in range(self._max_retries + 1):
            try:
                return await asyncio.to_thread(fn)
            except BedrockValidationError:
                raise
            except Exception as exc:
                code = _extract_aws_error_code(exc) or exc.__class__.__name__
                is_retryable = code in _RETRYABLE_CODES
                if is_retryable and attempt < self._max_retries:
                    delay = self._retry_base_delay_sec * (2**attempt)
                    await self._sleep(delay)
                    continue
                raise BedrockAPIError(
                    f"AWS Bedrock call failed ({code}): {exc}",
                    aws_error_code=code,
                ) from exc
        raise BedrockAPIError("AWS Bedrock retry loop exhausted unexpectedly.")

    @staticmethod
    def _parse_chunk(item: dict[str, Any], *, fallback_index: int) -> RetrievedChunk:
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
            chunk_id=chunk_id,
            text=text,
            score=score,
            source_uri=source_uri,
            metadata=metadata,
        )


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
