"""Shared governed execution pipeline for MCP tools and RAG evaluation CLI."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.factory import create_bedrock_gateway
from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.eval.faithfulness import FaithfulnessEvaluator
from claude_bedrock_mcp_server.exceptions import BedrockMCPError, BedrockValidationError
from claude_bedrock_mcp_server.governance.audit import AuditLogger
from claude_bedrock_mcp_server.governance.budget import BudgetLedger
from claude_bedrock_mcp_server.governance.guardrails import (
    GuardrailEnforcer,
    redact_nested,
    redact_text,
)


@dataclass
class ServerDependencies:
    """Injected runtime dependencies for the governed Bedrock MCP server."""

    settings: Settings
    gateway: BedrockGateway
    budget: BudgetLedger
    guardrails: GuardrailEnforcer
    audit: AuditLogger
    evaluator: FaithfulnessEvaluator

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ServerDependencies:
        """Build default wired dependencies from validated Settings."""
        cfg = settings or Settings()
        gateway = create_bedrock_gateway(cfg)
        return cls(
            settings=cfg,
            gateway=gateway,
            budget=BudgetLedger(max_session_usd=cfg.max_session_usd),
            guardrails=GuardrailEnforcer(
                gateway=gateway,
                guardrail_id=cfg.guardrail_id,
                guardrail_version=cfg.guardrail_version,
            ),
            audit=AuditLogger(max_entries=cfg.audit_buffer_size),
            evaluator=FaithfulnessEvaluator(
                min_faithfulness_score=cfg.min_faithfulness_score,
                min_citation_coverage=cfg.min_citation_coverage,
            ),
        )

    async def aclose(self) -> None:
        """Release underlying Bedrock gateway resources."""
        await self.gateway.aclose()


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
        deps.audit.record(
            tool_name=tool_name, mode=deps.settings.mode, model_id=model_id,
            cost_usd=cost_usd, outcome="success", params=params,
        )
        return payload
    except BedrockMCPError as exc:
        deps.audit.record(
            tool_name=tool_name, mode=deps.settings.mode, model_id=model_id,
            cost_usd=Decimal("0.000000"), outcome=exc.code, params=params,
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
) -> tuple[dict[str, Any], list[RetrievedChunk]]:
    """Retrieve Knowledge Base chunks with input guardrails and chunk PII redaction."""
    safe_query = await deps.guardrails.inspect_and_redact_input(query)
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
    safe_prompt = await deps.guardrails.inspect_and_redact_input(prompt)
    safe_system = (
        await deps.guardrails.inspect_and_redact_input(system_prompt)
        if system_prompt and system_prompt.strip()
        else None
    )

    deps.budget.check_preflight(
        model_id=resolved_model, prompt_text=safe_prompt, max_output_tokens=resolved_max
    )
    result = await deps.gateway.converse_claude(
        model_id=resolved_model,
        prompt=safe_prompt,
        system_prompt=safe_system,
        max_tokens=resolved_max,
        temperature=resolved_temp,
        guardrail_id=deps.settings.guardrail_id,
        guardrail_version=deps.settings.guardrail_version,
    )
    safe_output = await deps.guardrails.inspect_and_redact_output(result.text)
    call_cost = deps.budget.record_usage(model_id=resolved_model, usage=result.usage)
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
        deps, query=query, top_k=top_k, knowledge_base_id=knowledge_base_id
    )
    context_lines = "\n".join(f"[{c.chunk_id}] {c.text}" for c in chunks)
    rag_prompt = (
        "Answer the question strictly using the retrieved chunks below. "
        "Cite every claim inline as [cite:CHUNK_ID].\n\n"
        f"Question: {query}\n\nRetrieved Context:\n{context_lines}"
    )
    converse_payload, call_cost = await execute_converse(
        deps,
        prompt=rag_prompt,
        model_id=model_id,
        system_prompt="Enterprise compliance assistant. Cite chunks accurately.",
    )
    report = deps.evaluator.evaluate(answer=str(converse_payload["response"]), chunks=chunks)
    return (
        {
            "mode": deps.settings.mode,
            "model_id": converse_payload["model_id"],
            "answer": converse_payload["response"],
            "cost_usd": converse_payload["cost_usd"],
            "usage": converse_payload["usage"],
            "retrieval": retrieval_payload,
            "evaluation": report.to_dict(),
        },
        call_cost,
    )
