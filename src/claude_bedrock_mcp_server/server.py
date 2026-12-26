"""Official MCP server exposing governed Claude on AWS Bedrock and RAG eval tools."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from mcp.server.mcpserver import MCPServer

from claude_bedrock_mcp_server import __version__
from claude_bedrock_mcp_server.bedrock.models import RetrievedChunk
from claude_bedrock_mcp_server.runtime import (
    ServerDependencies,
    execute_converse,
    execute_grounded_rag,
    execute_retrieve,
)
from claude_bedrock_mcp_server.tool_runner import run_tool


def create_mcp_server(deps: ServerDependencies | None = None) -> MCPServer[Any]:
    """Create and configure the governed Claude on AWS Bedrock MCP server."""
    ctx = deps or ServerDependencies.from_settings()

    @asynccontextmanager
    async def _lifespan(_: MCPServer[Any]) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await ctx.aclose()

    server = MCPServer(
        name="claude-bedrock-mcp-server",
        instructions=(
            "Governed Claude on AWS Bedrock MCP server. Enforces pre-flight Decimal USD "
            "session budgets, deterministic PII redaction, dual-layer guardrails, and "
            "citation-grounded RAG faithfulness evaluation."
        ),
        version=__version__,
        lifespan=_lifespan,
    )

    @server.tool(
        description=(
            "Retrieve AWS Bedrock Knowledge Base chunks with bounded pagination and PII redaction."
        )
    )
    async def bedrock_retrieve_knowledge(
        query: str, top_k: int = 5, knowledge_base_id: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "query": query,
            "top_k": top_k,
            "knowledge_base_id": knowledge_base_id,
        }

        async def _op() -> tuple[dict[str, Any], Decimal]:
            payload, _ = await execute_retrieve(
                ctx, query=query, top_k=top_k, knowledge_base_id=knowledge_base_id
            )
            return payload, Decimal("0.000000")

        return await run_tool(
            ctx,
            tool_name="bedrock_retrieve_knowledge",
            params=params,
            model_id=None,
            action_fn=_op,
        )

    @server.tool(
        description=(
            "Invoke Claude on AWS Bedrock Converse with pre-flight Decimal USD budget "
            "enforcement, PII redaction, and optional Bedrock Guardrails."
        )
    )
    async def bedrock_converse_claude(
        prompt: str,
        model_id: str | None = None,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        resolved_model = (model_id or ctx.settings.default_model_id).strip()
        params: dict[str, Any] = {
            "prompt": prompt,
            "model_id": resolved_model,
            "system_prompt": system_prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }

        async def _op() -> tuple[dict[str, Any], Decimal]:
            return await execute_converse(
                ctx,
                prompt=prompt,
                model_id=resolved_model,
                system_prompt=system_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
            )

        return await run_tool(
            ctx,
            tool_name="bedrock_converse_claude",
            params=params,
            model_id=resolved_model,
            action_fn=_op,
        )

    @server.tool(
        description=(
            "Run end-to-end governed RAG: retrieve chunks, invoke Claude with inline citations, "
            "and score response faithfulness automatically."
        )
    )
    async def bedrock_grounded_rag(
        query: str,
        top_k: int = 4,
        model_id: str | None = None,
        knowledge_base_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_model = (model_id or ctx.settings.default_model_id).strip()
        params: dict[str, Any] = {
            "query": query,
            "top_k": top_k,
            "model_id": resolved_model,
            "knowledge_base_id": knowledge_base_id,
        }

        async def _op() -> tuple[dict[str, Any], Decimal]:
            return await execute_grounded_rag(
                ctx,
                query=query,
                top_k=top_k,
                model_id=resolved_model,
                knowledge_base_id=knowledge_base_id,
            )

        return await run_tool(
            ctx,
            tool_name="bedrock_grounded_rag",
            params=params,
            model_id=resolved_model,
            action_fn=_op,
        )

    @server.tool(
        description=(
            "Evaluate an answer for hallucinated citations and claim-level lexical grounding "
            "against retrieved context chunks."
        )
    )
    async def bedrock_evaluate_rag_response(
        answer: str, chunks: list[dict[str, Any]]
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"answer": answer, "chunks": chunks}

        async def _op() -> tuple[dict[str, Any], Decimal]:
            parsed = [
                RetrievedChunk(
                    chunk_id=str(c["chunk_id"]),
                    text=str(c["text"]),
                    score=Decimal(str(c.get("score", "0.90"))),
                    source_uri=str(c.get("source_uri", "s3://eval/chunk")),
                    metadata={str(k): str(v) for k, v in c.get("metadata", {}).items()},
                )
                for c in chunks
            ]
            report = ctx.evaluator.evaluate(answer=answer, chunks=parsed)
            return report.to_dict(), Decimal("0.000000")

        return await run_tool(
            ctx,
            tool_name="bedrock_evaluate_rag_response",
            params=params,
            model_id=None,
            action_fn=_op,
        )

    @server.tool(
        description=(
            "Return current Decimal USD session spend, remaining budget, token totals, "
            "and recent bounded audit summary."
        )
    )
    async def bedrock_get_budget_status(audit_limit: int = 10) -> dict[str, Any]:
        params: dict[str, Any] = {"audit_limit": audit_limit}

        async def _op() -> tuple[dict[str, Any], Decimal]:
            return (
                {
                    "mode": ctx.settings.mode,
                    "budget": ctx.budget.snapshot(),
                    "audit_buffer_count": len(ctx.audit),
                    "recent_audit": ctx.audit.recent(limit=audit_limit),
                },
                Decimal("0.000000"),
            )

        return await run_tool(
            ctx,
            tool_name="bedrock_get_budget_status",
            params=params,
            model_id=None,
            action_fn=_op,
        )

    return server


def main() -> None:
    """Run the governed Claude on AWS Bedrock MCP server over stdio."""
    create_mcp_server().run(transport="stdio")


if __name__ == "__main__":
    main()
