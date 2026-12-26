"""Shared governed execution pipeline for MCP tools and RAG evaluation CLI."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.claude_models import ignored_parameters
from claude_bedrock_mcp_server.dependencies import ServerDependencies as ServerDependencies
from claude_bedrock_mcp_server.exceptions import (
    BedrockEvalError,
    BedrockMCPError,
    BedrockValidationError,
)
from claude_bedrock_mcp_server.governance.guardrails import redact_nested, redact_text


async def run_governed(
    deps: ServerDependencies,
    *,
    tool_name: str,
    params: dict[str, Any],
    model_id: str | None,
    action_fn: Callable[[], Awaitable[tuple[dict[str, Any], Decimal]]],
) -> dict[str, Any]:
    """Execute a tool operation with structured SHA-256 audit telemetry."""
    try:
        payload, cost_usd = await action_fn()
        evaluation = payload.get("evaluation")
        eval_failed = isinstance(evaluation, dict) and evaluation.get("passed") is False
        deps.audit.record(
            tool_name=tool_name,
            mode=deps.settings.mode,
            model_id=model_id,
            cost_usd=cost_usd,
            outcome="eval_failed" if eval_failed else "success",
            params=params,
        )
        return payload
    except BedrockMCPError as exc:
        outcome = "eval_failed" if isinstance(exc, BedrockEvalError) else exc.code
        recorded_cost = (
            exc.cost_usd
            if isinstance(exc, BedrockEvalError) and exc.cost_usd is not None
            else Decimal("0.000000")
        )
        deps.audit.record(
            tool_name=tool_name,
            mode=deps.settings.mode,
            model_id=model_id,
            cost_usd=recorded_cost,
            outcome=outcome,
            params=params,
            detail=redact_text(exc.message),
        )
        raise


def _resolve_kb_id(deps: ServerDependencies, knowledge_base_id: str | None) -> str:
    kb_id = (knowledge_base_id or deps.settings.knowledge_base_id or "").strip()
    if kb_id:
        return kb_id
    if deps.settings.mode == "sandbox":
        return "SANDBOXKB01"
    raise BedrockValidationError(
        "knowledge_base_id is required in live mode (set BEDROCK_KNOWLEDGE_BASE_ID)."
    )


async def execute_retrieve(
    deps: ServerDependencies,
    *,
    query: str,
    top_k: int = 5,
    knowledge_base_id: str | None = None,
    apply_aws_guardrail: bool = True,
) -> tuple[dict[str, Any], list[RetrievedChunk]]:
    """Retrieve Knowledge Base chunks with input guardrails and chunk PII redaction."""
    safe_query = await deps.guardrails.inspect_and_redact_input(
        query, apply_aws_guardrail=apply_aws_guardrail
    )
    kb_id = _resolve_kb_id(deps, knowledge_base_id)
    result = await deps.gateway.retrieve_knowledge(
        knowledge_base_id=kb_id, query=safe_query, top_k=top_k, max_pages=deps.settings.max_pages
    )
    redacted_chunks = [
        RetrievedChunk(
            chunk_id=c.chunk_id,
            text=redact_text(c.text),
            score=c.score,
            source_uri=c.source_uri,
            metadata=redact_nested(c.metadata),
        )
        for c in result.chunks
    ]
    payload = {
        "mode": deps.settings.mode,
        "knowledge_base_id": result.knowledge_base_id,
        "pages_fetched": result.pages_fetched,
        "truncated": result.truncated,
        "count": len(redacted_chunks),
        "chunks": [c.to_dict() for c in redacted_chunks],
    }
    return payload, redacted_chunks


async def execute_converse(
    deps: ServerDependencies,
    *,
    prompt: str,
    model_id: str | None = None,
    system_prompt: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> tuple[dict[str, Any], Decimal]:
    """Invoke Claude on Bedrock with PII redaction, guardrails, and Decimal budget cap."""
    resolved_model = (model_id or deps.settings.default_model_id).strip()
    resolved_max = max_tokens if max_tokens is not None else deps.settings.max_tokens
    resolved_temp = temperature if temperature is not None else deps.settings.temperature
    safe_prompt = await deps.guardrails.inspect_and_redact_input(prompt, apply_aws_guardrail=False)
    safe_system = (
        await deps.guardrails.inspect_and_redact_input(system_prompt, apply_aws_guardrail=False)
        if system_prompt and system_prompt.strip()
        else None
    )

    combined_chars = len(safe_prompt) + (len(safe_system) if safe_system else 0)
    est_input_tokens = max(1, math.ceil(combined_chars / 4))
    reservation_id = deps.budget.reserve_budget(
        model_id=resolved_model,
        estimated_input_tokens=est_input_tokens,
        max_output_tokens=resolved_max,
    )
    try:
        result = await deps.gateway.converse_claude(
            model_id=resolved_model,
            prompt=safe_prompt,
            system_prompt=safe_system,
            max_tokens=resolved_max,
            temperature=resolved_temp,
            guardrail_id=deps.settings.guardrail_id,
            guardrail_version=deps.settings.guardrail_version,
        )
    except Exception:
        deps.budget.release_reservation(reservation_id)
        raise

    call_cost = deps.budget.reconcile_reservation(
        reservation_id,
        result.usage.input_tokens,
        result.usage.output_tokens,
    )
    safe_output = await deps.guardrails.inspect_and_redact_output(
        result.text, apply_aws_guardrail=False
    )
    payload = {
        "mode": deps.settings.mode,
        "model_id": result.model_id,
        "response": safe_output,
        "stop_reason": result.stop_reason,
        "guardrail_action": result.guardrail_action,
        "usage": {
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
        },
        "cost_usd": str(call_cost),
        **ignored_parameters(resolved_model, temperature=temperature),
    }
    return payload, call_cost


async def execute_grounded_rag(
    deps: ServerDependencies,
    *,
    query: str,
    top_k: int = 4,
    model_id: str | None = None,
    knowledge_base_id: str | None = None,
) -> tuple[dict[str, Any], Decimal]:
    """Run retrieve -> citation-grounded Claude converse -> automatic faithfulness evaluation."""
    retrieval_payload, chunks = await execute_retrieve(
        deps,
        query=query,
        top_k=top_k,
        knowledge_base_id=knowledge_base_id,
        apply_aws_guardrail=False,
    )
    deps.guardrails.scan_untrusted_context(chunks)
    safe_query = redact_text(query)
    context_lines = "\n".join(f"[{c.chunk_id}] {c.text}" for c in chunks)
    rag_prompt = (
        "Answer the question strictly using the retrieved chunks below. "
        "Cite every claim inline as [cite:CHUNK_ID].\n\n"
        f"Question: {safe_query}\n\nRetrieved Context:\n{context_lines}"
    )
    converse_payload, call_cost = await execute_converse(
        deps,
        prompt=rag_prompt,
        model_id=model_id,
        system_prompt="Enterprise compliance assistant. Cite chunks accurately.",
    )
    report = deps.evaluator.evaluate(answer=str(converse_payload["response"]), chunks=chunks)
    if deps.settings.fail_closed_on_eval and not report.passed:
        raise BedrockEvalError(
            f"Grounded RAG failed faithfulness gate: {report.verdict}", cost_usd=call_cost
        )
    return (
        {
            "mode": deps.settings.mode,
            "model_id": converse_payload["model_id"],
            "answer": converse_payload["response"],
            "cost_usd": converse_payload["cost_usd"],
            "usage": converse_payload["usage"],
            "stop_reason": converse_payload["stop_reason"],
            "retrieval": retrieval_payload,
            "evaluation": report.to_dict(),
        },
        call_cost,
    )
