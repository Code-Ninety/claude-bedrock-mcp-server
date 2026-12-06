"""Dependency container wiring gateway, budget, guardrails, audit, and evaluator."""

from __future__ import annotations

from dataclasses import dataclass

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.factory import create_bedrock_gateway
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.eval.faithfulness import FaithfulnessEvaluator
from claude_bedrock_mcp_server.governance.audit import AuditLogger
from claude_bedrock_mcp_server.governance.budget import BudgetLedger
from claude_bedrock_mcp_server.governance.guardrails import GuardrailEnforcer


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
