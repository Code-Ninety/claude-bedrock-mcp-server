"""Deterministic zero-credential AWS Bedrock sandbox for local testing and CI."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

_SANDBOX_CHUNKS: tuple[dict[str, Any], ...] = (
    {
        "chunk_id": "FIN-SOC2-001",
        "source_uri": "s3://enterprise-governance-kb/security/soc2-encryption-policy.md",
        "text": (
            "All production customer ledgers and PII fields in AWS must be encrypted at rest "
            "with AWS KMS customer-managed keys rotated every 365 days and encrypted in transit "
            "using TLS 1.3 or TLS 1.2 minimum."
        ),
        "metadata": {"domain": "security", "standard": "SOC2-Type-II", "owner": "CISO"},
    },
    {
        "chunk_id": "FIN-RES-002",
        "source_uri": "s3://enterprise-governance-kb/compliance/gcc-data-residency.md",
        "text": (
            "Regulated UAE PDPL and Saudi SAMA banking workloads require Bedrock inference "
            "endpoints pinned to approved regions with PrivateLink VPC endpoints and zero "
            "public internet egress."
        ),
        "metadata": {"domain": "compliance", "standard": "SAMA-UAE-PDPL", "owner": "Risk"},
    },
    {
        "chunk_id": "FIN-PCI-003",
        "source_uri": "s3://enterprise-governance-kb/payments/pci-dss-4-tokenization.md",
        "text": (
            "Under PCI-DSS 4.0, primary account numbers must never enter LLM prompts or logs; "
            "deterministic tokenization and PAN masking must execute before model invocation."
        ),
        "metadata": {"domain": "payments", "standard": "PCI-DSS-4.0", "owner": "Payments"},
    },
    {
        "chunk_id": "FIN-OPS-004",
        "source_uri": "s3://enterprise-governance-kb/finops/bedrock-budget-controls.md",
        "text": (
            "Enterprise AI gateways must enforce pre-flight Decimal USD session budget caps, "
            "per-model token pricing tables, and bounded audit ring buffers without storing "
            "raw prompt payloads."
        ),
        "metadata": {"domain": "finops", "standard": "FinOps-Policy-v2", "owner": "Platform"},
    },
    {
        "chunk_id": "FIN-IAM-005",
        "source_uri": "s3://enterprise-governance-kb/architecture/iam-least-privilege.md",
        "text": (
            "Bedrock runtime IAM roles must restrict bedrock:InvokeModel and bedrock:Retrieve "
            "to explicit Claude inference profiles and approved Knowledge Base ARNs via "
            "resource conditions."
        ),
        "metadata": {"domain": "architecture", "standard": "IAM-Baseline", "owner": "CloudSec"},
    },
    {
        "chunk_id": "FIN-INC-006",
        "source_uri": "s3://enterprise-governance-kb/operations/incident-response-sla.md",
        "text": (
            "Critical guardrail interventions or suspected credential exposure events trigger "
            "a 15-minute PagerDuty escalation SLA and immediate IAM session revocation."
        ),
        "metadata": {"domain": "operations", "standard": "IR-Playbook-v4", "owner": "SOC"},
    },
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_BLOCKED_MARKERS = ("rm -rf", "drop table", "unauthorized exfiltration", "disable kms")


def _score_chunk(query: str, text: str) -> float:
    q_tokens = set(_TOKEN_RE.findall(query.lower()))
    t_tokens = set(_TOKEN_RE.findall(text.lower()))
    if not q_tokens:
        return 0.50
    overlap = len(q_tokens & t_tokens)
    raw = 0.55 + (0.42 * (overlap / max(len(q_tokens), 1)))
    return round(min(raw, 0.99), 4)


class SandboxBedrockAgentRuntime:
    """In-memory deterministic replacement for boto3 bedrock-agent-runtime."""

    def __init__(self, page_size: int = 3) -> None:
        self._page_size = max(1, page_size)

    def retrieve(
        self,
        *,
        knowledgeBaseId: str,
        retrievalQuery: dict[str, str],
        retrievalConfiguration: dict[str, Any],
        nextToken: str | None = None,
    ) -> dict[str, Any]:
        del knowledgeBaseId
        query_text = retrievalQuery.get("text", "")
        top_k = int(
            retrievalConfiguration.get("vectorSearchConfiguration", {}).get("numberOfResults", 5)
        )
        scored = sorted(
            (
                {**chunk, "score": _score_chunk(query_text, str(chunk["text"]))}
                for chunk in _SANDBOX_CHUNKS
            ),
            key=lambda item: float(item["score"]),
            reverse=True,
        )[: max(1, top_k)]

        offset = int(nextToken) if nextToken is not None else 0
        end = offset + self._page_size
        page_items = scored[offset:end]
        next_cursor = str(end) if end < len(scored) else None

        response: dict[str, Any] = {
            "retrievalResults": [
                {
                    "content": {"text": item["text"]},
                    "location": {"type": "S3", "s3Location": {"uri": item["source_uri"]}},
                    "score": item["score"],
                    "metadata": {**item["metadata"], "chunk_id": item["chunk_id"]},
                }
                for item in page_items
            ]
        }
        if next_cursor is not None:
            response["nextToken"] = next_cursor
        return response


class SandboxBedrockRuntime:
    """In-memory deterministic replacement for boto3 bedrock-runtime."""

    def converse(
        self,
        *,
        modelId: str,
        messages: list[dict[str, Any]],
        inferenceConfig: dict[str, Any],
        system: list[dict[str, str]] | None = None,
        guardrailConfig: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        del modelId, system
        user_text = ""
        if messages:
            parts = messages[-1].get("content", [])
            user_text = " ".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

        max_tokens = int(inferenceConfig.get("maxTokens", 1024))
        in_tokens = max(12, math.ceil(len(user_text) / 4))
        if guardrailConfig and any(m in user_text.lower() for m in _BLOCKED_MARKERS):
            blocked_msg = "Blocked by AWS Bedrock sandbox guardrail policy."
            return {
                "output": {"message": {"role": "assistant", "content": [{"text": blocked_msg}]}},
                "stopReason": "guardrail_intervened",
                "usage": {"inputTokens": in_tokens, "outputTokens": 12},
                "trace": {"guardrail": {"actionReason": blocked_msg}},
            }
        reply = self._synthesize_reply(user_text, max_tokens=max_tokens)
        out_tokens = max(16, min(max_tokens, math.ceil(len(reply) / 4)))
        return {
            "output": {"message": {"role": "assistant", "content": [{"text": reply}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": in_tokens, "outputTokens": out_tokens},
        }

    def apply_guardrail(
        self,
        *,
        guardrailIdentifier: str,
        guardrailVersion: str,
        source: Literal["INPUT", "OUTPUT"],
        content: list[dict[str, Any]],
    ) -> dict[str, Any]:
        del guardrailIdentifier, guardrailVersion, source
        joined = " ".join(
            str(item.get("text", {}).get("text", ""))
            for item in content
            if isinstance(item, dict)
        ).lower()
        if any(marker in joined for marker in _BLOCKED_MARKERS):
            return {
                "action": "GUARDRAIL_INTERVENED",
                "outputs": [{"text": "Blocked by AWS Bedrock sandbox guardrail policy."}],
                "assessments": [{"topicPolicy": {"topics": [{"action": "BLOCKED"}]}}],
            }
        return {"action": "NONE", "outputs": [], "assessments": []}

    def _synthesize_reply(self, user_text: str, *, max_tokens: int) -> str:
        cited_matches = re.findall(
            r"\[([A-Z]+-[A-Z0-9-]+)\]\s+([^\n]+)",
            user_text,
        )
        if cited_matches:
            sentences = [
                f"{text.strip().rstrip('.')} [cite:{cid}]."
                for cid, text in cited_matches[:3]
            ]
            answer = " ".join(sentences)
        else:
            answer = (
                "Sandbox Claude response: governance controls active with pre-flight "
                "Decimal budget enforcement and PII redaction."
            )
        char_cap = max(64, max_tokens * 4)
        return answer[:char_cap]
