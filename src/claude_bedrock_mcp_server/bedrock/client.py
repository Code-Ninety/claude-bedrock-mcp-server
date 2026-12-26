"""Governed AWS Bedrock gateway with bounded pagination and retry handling."""

from __future__ import annotations

import asyncio
import functools
import random
from collections.abc import Callable
from typing import Any, Literal

from claude_bedrock_mcp_server.bedrock.models import (
    RETRYABLE_AWS_ERROR_CODES,
    AsyncSleepFn,
    BedrockAgentRuntimeProtocol,
    BedrockRuntimeProtocol,
    ConverseResult,
    GuardrailDecision,
    JitterFn,
    RetrievedChunk,
    RetrieveResult,
    TokenUsage,
    extract_aws_error_code,
    extract_guardrail_reason,
    parse_retrieved_chunk,
)
from claude_bedrock_mcp_server.claude_models import inference_config
from claude_bedrock_mcp_server.exceptions import (
    BedrockAPIError,
    BedrockGuardrailError,
    BedrockValidationError,
)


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
        jitter_fn: JitterFn | None = None,
    ) -> None:
        self._runtime = runtime_client
        self._agent = agent_client
        self._max_retries = max_retries
        self._retry_base_delay_sec = retry_base_delay_sec
        self._sleep = sleep_fn or asyncio.sleep
        self._jitter: JitterFn = jitter_fn or (lambda: random.uniform(0.0, 0.25))

    async def retrieve_knowledge(
        self,
        *,
        knowledge_base_id: str,
        query: str,
        top_k: int = 5,
        max_pages: int = 10,
    ) -> RetrieveResult:
        """Retrieve up to top_k Knowledge Base chunks across at most max_pages nextToken pages."""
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
                chunks.append(parse_retrieved_chunk(item, fallback_index=len(chunks) + idx + 1))
            if len(chunks) >= top_k:
                break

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
            chunks=chunks[:top_k],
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
            "inferenceConfig": inference_config(model_id, max_tokens, temperature),
        }
        if system_prompt and system_prompt.strip():
            kwargs["system"] = [{"text": system_prompt.strip()}]
        if guardrail_id and guardrail_id.strip():
            kwargs["guardrailConfig"] = {
                "guardrailIdentifier": guardrail_id.strip(),
                "guardrailVersion": guardrail_version.strip(),
                "trace": "enabled",
            }

        response = await self._call_with_retry(functools.partial(self._runtime.converse, **kwargs))
        content = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(
            str(block.get("text", "")) for block in content if isinstance(block, dict)
        ).strip()
        stop_reason = str(response.get("stopReason", "unknown"))
        if stop_reason == "guardrail_intervened":
            raise BedrockGuardrailError(extract_guardrail_reason(response, text))
        usage_raw = response.get("usage", {})
        return ConverseResult(
            model_id=model_id,
            text=text,
            stop_reason=stop_reason,
            usage=TokenUsage(
                input_tokens=int(usage_raw.get("inputTokens", 0)),
                output_tokens=int(usage_raw.get("outputTokens", 0)),
            ),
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
            functools.partial(
                self._runtime.apply_guardrail,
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
            except (BedrockValidationError, BedrockGuardrailError):
                raise
            except Exception as exc:
                code = extract_aws_error_code(exc) or exc.__class__.__name__
                if code in RETRYABLE_AWS_ERROR_CODES and attempt < self._max_retries:
                    base_delay = self._retry_base_delay_sec * (2**attempt)
                    jitter = max(0.0, min(0.25, float(self._jitter())))
                    await self._sleep(base_delay + jitter)
                    continue
                raise BedrockAPIError(
                    f"AWS Bedrock call failed ({code}): {exc}", aws_error_code=code
                ) from exc
        raise BedrockAPIError("AWS Bedrock retry loop exhausted unexpectedly.")
