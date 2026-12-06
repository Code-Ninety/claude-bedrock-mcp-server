"""Tests for BedrockGateway API contracts, bounded pagination, retries, and lifecycle."""

from __future__ import annotations

import builtins
import sys
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.factory import create_bedrock_gateway
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.eval.faithfulness import FaithfulnessEvaluator
from claude_bedrock_mcp_server.exceptions import (
    BedrockAPIError,
    BedrockConfigError,
    BedrockGuardrailError,
    BedrockValidationError,
)
from claude_bedrock_mcp_server.governance.audit import AuditLogger
from claude_bedrock_mcp_server.governance.budget import BudgetLedger
from claude_bedrock_mcp_server.governance.guardrails import GuardrailEnforcer
from claude_bedrock_mcp_server.runtime import ServerDependencies, execute_converse


class FakeAwsClientError(Exception):
    def __init__(self, code: str, message: str = "aws error") -> None:
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


class SpyRuntimeClient:
    def __init__(self, *, fail_codes: list[str] | None = None) -> None:
        self.converse_calls: list[dict[str, Any]] = []
        self.guardrail_calls: list[dict[str, Any]] = []
        self.fail_codes = list(fail_codes or [])
        self.closed = False

    def converse(
        self,
        *,
        modelId: str,
        messages: list[dict[str, Any]],
        inferenceConfig: dict[str, Any],
        system: list[dict[str, str]] | None = None,
        guardrailConfig: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.converse_calls.append(
            {
                "modelId": modelId,
                "messages": messages,
                "inferenceConfig": inferenceConfig,
                "system": system,
                "guardrailConfig": guardrailConfig,
            }
        )
        if self.fail_codes:
            raise FakeAwsClientError(self.fail_codes.pop(0))
        return {
            "output": {"message": {"role": "assistant", "content": [{"text": "Verified."}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 42, "outputTokens": 12},
        }

    def apply_guardrail(
        self,
        *,
        guardrailIdentifier: str,
        guardrailVersion: str,
        source: Literal["INPUT", "OUTPUT"],
        content: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self.guardrail_calls.append(
            {
                "guardrailIdentifier": guardrailIdentifier,
                "guardrailVersion": guardrailVersion,
                "source": source,
                "content": content,
            }
        )
        return {"action": "NONE", "outputs": [], "assessments": []}

    def close(self) -> None:
        self.closed = True


class PaginatedAgentClient:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self._pages = pages
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def retrieve(
        self,
        *,
        knowledgeBaseId: str,
        retrievalQuery: dict[str, str],
        retrievalConfiguration: dict[str, Any],
        nextToken: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "knowledgeBaseId": knowledgeBaseId,
                "retrievalQuery": retrievalQuery,
                "retrievalConfiguration": retrievalConfiguration,
                "nextToken": nextToken,
            }
        )
        idx = len(self.calls) - 1
        return self._pages[idx]

    def close(self) -> None:
        self.closed = True


async def test_converse_exact_payload_contract() -> None:
    runtime = SpyRuntimeClient()
    agent = PaginatedAgentClient([{"retrievalResults": []}])
    gw = BedrockGateway(runtime_client=runtime, agent_client=agent)

    res = await gw.converse_claude(
        model_id="us.anthropic.claude-sonnet-4-20250514-v1:0",
        prompt="Summarize KMS policy",
        system_prompt="Be concise",
        max_tokens=256,
        temperature=0.1,
        guardrail_id="gr-123",
        guardrail_version="1",
    )
    assert res.text == "Verified."
    assert res.usage.input_tokens == 42
    assert res.guardrail_action == "APPLIED"
    call = runtime.converse_calls[0]
    assert call["messages"] == [{"role": "user", "content": [{"text": "Summarize KMS policy"}]}]
    assert call["system"] == [{"text": "Be concise"}]
    assert call["inferenceConfig"] == {"maxTokens": 256, "temperature": 0.1}
    assert call["guardrailConfig"] == {
        "guardrailIdentifier": "gr-123",
        "guardrailVersion": "1",
        "trace": "enabled",
    }


async def test_converse_omits_optional_system_and_guardrail_when_unset() -> None:
    runtime = SpyRuntimeClient()
    agent = PaginatedAgentClient([{"retrievalResults": []}])
    gw = BedrockGateway(runtime_client=runtime, agent_client=agent)

    res = await gw.converse_claude(
        model_id="us.anthropic.claude-sonnet-4-20250514-v1:0",
        prompt="Hello",
    )
    assert res.guardrail_action == "NONE"
    assert runtime.converse_calls[0]["system"] is None
    assert runtime.converse_calls[0]["guardrailConfig"] is None


async def test_retry_exponential_backoff_on_throttling() -> None:
    delays: list[float] = []

    async def fake_sleep(sec: float) -> None:
        delays.append(sec)

    runtime = SpyRuntimeClient(fail_codes=["ThrottlingException", "ServiceUnavailableException"])
    agent = PaginatedAgentClient([{"retrievalResults": []}])
    gw = BedrockGateway(
        runtime_client=runtime,
        agent_client=agent,
        max_retries=3,
        retry_base_delay_sec=0.5,
        sleep_fn=fake_sleep,
        jitter_fn=lambda: 0.0,
    )
    res = await gw.converse_claude(
        model_id="us.anthropic.claude-sonnet-4-20250514-v1:0",
        prompt="Retry test",
    )
    assert res.text == "Verified."
    assert delays == [0.5, 1.0]
    assert len(runtime.converse_calls) == 3


async def test_retry_adds_bounded_jitter() -> None:
    deterministic_delays: list[float] = []

    async def record_det(sec: float) -> None:
        deterministic_delays.append(sec)

    gw_det = BedrockGateway(
        runtime_client=SpyRuntimeClient(
            fail_codes=["ThrottlingException", "ModelTimeoutException"]
        ),
        agent_client=PaginatedAgentClient([]),
        max_retries=3,
        retry_base_delay_sec=0.5,
        sleep_fn=record_det,
        jitter_fn=lambda: 0.15,
    )
    await gw_det.converse_claude(
        model_id="us.anthropic.claude-sonnet-4-20250514-v1:0", prompt="Jitter test"
    )
    assert deterministic_delays == pytest.approx([0.65, 1.15])

    default_delays: list[float] = []

    async def record_def(sec: float) -> None:
        default_delays.append(sec)

    gw_def = BedrockGateway(
        runtime_client=SpyRuntimeClient(fail_codes=["ThrottlingException", "ThrottlingException"]),
        agent_client=PaginatedAgentClient([]),
        max_retries=3,
        retry_base_delay_sec=0.5,
        sleep_fn=record_def,
    )
    await gw_def.converse_claude(
        model_id="us.anthropic.claude-sonnet-4-20250514-v1:0", prompt="Default jitter"
    )
    assert 0.5 <= default_delays[0] <= 0.75
    assert 1.0 <= default_delays[1] <= 1.25


async def test_converse_guardrail_intervened_raises_error() -> None:
    class InterveningRuntime(SpyRuntimeClient):
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            self.converse_calls.append(kwargs)
            return {
                "output": {
                    "message": {
                        "role": "assistant",
                        "content": [{"text": "Blocked by topic policy"}],
                    }
                },
                "stopReason": "guardrail_intervened",
                "usage": {"inputTokens": 20, "outputTokens": 5},
                "trace": {"guardrail": {"actionReason": "Denied topic detected"}},
            }

    gw = BedrockGateway(runtime_client=InterveningRuntime(), agent_client=PaginatedAgentClient([]))
    with pytest.raises(BedrockGuardrailError, match="guardrail_intervened") as exc_info:
        await gw.converse_claude(
            model_id="us.anthropic.claude-sonnet-4-20250514-v1:0",
            prompt="Restricted topic",
            guardrail_id="gr-123",
            guardrail_version="1",
        )
    assert "Blocked by topic policy" in str(exc_info.value)
    assert "Denied topic detected" in str(exc_info.value)


async def test_execute_converse_uses_single_pass_inline_guardrail() -> None:
    runtime = SpyRuntimeClient()
    agent = PaginatedAgentClient([])
    gw = BedrockGateway(runtime_client=runtime, agent_client=agent)
    cfg = Settings(mode="sandbox", guardrail_id="gr-fin-01", guardrail_version="2")
    deps = ServerDependencies(
        settings=cfg,
        gateway=gw,
        budget=BudgetLedger(max_session_usd=cfg.max_session_usd),
        guardrails=GuardrailEnforcer(
            gateway=gw, guardrail_id=cfg.guardrail_id, guardrail_version=cfg.guardrail_version
        ),
        audit=AuditLogger(max_entries=10),
        evaluator=FaithfulnessEvaluator(),
    )
    payload, _ = await execute_converse(
        deps, prompt="Summarize SOC 2 controls", system_prompt="Be concise"
    )
    assert payload["guardrail_action"] == "APPLIED"
    assert len(runtime.converse_calls) == 1
    assert runtime.converse_calls[0]["guardrailConfig"] == {
        "guardrailIdentifier": "gr-fin-01",
        "guardrailVersion": "2",
        "trace": "enabled",
    }
    assert runtime.guardrail_calls == []


async def test_retry_exhaustion_raises_bedrock_api_error() -> None:
    async def noop_sleep(_: float) -> None:
        return None

    runtime = SpyRuntimeClient(fail_codes=["ThrottlingException", "ThrottlingException"])
    agent = PaginatedAgentClient([])
    gw = BedrockGateway(
        runtime_client=runtime, agent_client=agent, max_retries=1, sleep_fn=noop_sleep
    )
    with pytest.raises(BedrockAPIError) as exc_info:
        await gw.converse_claude(
            model_id="us.anthropic.claude-sonnet-4-20250514-v1:0", prompt="Fail"
        )
    assert exc_info.value.aws_error_code == "ThrottlingException"


async def test_non_retryable_aws_error_fails_immediately() -> None:
    delays: list[float] = []

    async def fake_sleep(sec: float) -> None:
        delays.append(sec)

    runtime = SpyRuntimeClient(fail_codes=["ValidationException"])
    agent = PaginatedAgentClient([])
    gw = BedrockGateway(
        runtime_client=runtime, agent_client=agent, max_retries=3, sleep_fn=fake_sleep
    )
    with pytest.raises(BedrockAPIError) as exc_info:
        await gw.converse_claude(
            model_id="us.anthropic.claude-sonnet-4-20250514-v1:0", prompt="Bad"
        )
    assert exc_info.value.aws_error_code == "ValidationException"
    assert delays == []


async def test_retrieve_bounded_pagination_and_truncation() -> None:
    pages: list[dict[str, Any]] = [
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 1"}, "score": 0.91, "metadata": {"chunk_id": "C1"}}
            ],
            "nextToken": "tok-1",
        },
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 2"}, "score": 0.88, "metadata": {"chunk_id": "C2"}}
            ],
            "nextToken": "tok-2",
        },
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 3"}, "score": 0.80, "metadata": {"chunk_id": "C3"}}
            ],
        },
    ]
    gw = BedrockGateway(runtime_client=SpyRuntimeClient(), agent_client=PaginatedAgentClient(pages))
    res = await gw.retrieve_knowledge(
        knowledge_base_id="K8Z9M1Q2W3", query="encryption", top_k=5, max_pages=2
    )
    assert res.pages_fetched == 2
    assert res.truncated is True
    assert [c.chunk_id for c in res.chunks] == ["C1", "C2"]
    assert res.chunks[0].score == Decimal("0.9100")


async def test_retrieve_stops_pagination_at_top_k_and_slices_multi_page() -> None:
    pages: list[dict[str, Any]] = [
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 1"}, "score": 0.95, "metadata": {"chunk_id": "C1"}},
                {"content": {"text": "Chunk 2"}, "score": 0.92, "metadata": {"chunk_id": "C2"}},
            ],
            "nextToken": "tok-1",
        },
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 3"}, "score": 0.90, "metadata": {"chunk_id": "C3"}},
                {"content": {"text": "Chunk 4"}, "score": 0.85, "metadata": {"chunk_id": "C4"}},
            ],
            "nextToken": "tok-2",
        },
        {
            "retrievalResults": [
                {"content": {"text": "Chunk 5"}, "score": 0.80, "metadata": {"chunk_id": "C5"}}
            ],
        },
    ]
    agent = PaginatedAgentClient(pages)
    gw = BedrockGateway(runtime_client=SpyRuntimeClient(), agent_client=agent)
    res = await gw.retrieve_knowledge(
        knowledge_base_id="K8Z9M1Q2W3", query="encryption", top_k=3, max_pages=5
    )
    assert res.pages_fetched == 2
    assert len(agent.calls) == 2
    assert res.truncated is False
    assert [c.chunk_id for c in res.chunks] == ["C1", "C2", "C3"]


async def test_retrieve_rejects_cyclic_next_token() -> None:
    pages = [
        {"retrievalResults": [], "nextToken": "loop"},
        {"retrievalResults": [], "nextToken": "loop"},
    ]
    gw = BedrockGateway(runtime_client=SpyRuntimeClient(), agent_client=PaginatedAgentClient(pages))
    with pytest.raises(BedrockAPIError, match="cyclic nextToken"):
        await gw.retrieve_knowledge(knowledge_base_id="K8Z9M1Q2W3", query="loop")


async def test_retrieve_validates_empty_query() -> None:
    gw = BedrockGateway(runtime_client=SpyRuntimeClient(), agent_client=PaginatedAgentClient([]))
    with pytest.raises(BedrockValidationError, match="empty"):
        await gw.retrieve_knowledge(knowledge_base_id="K8Z9M1Q2W3", query="   ")


async def test_gateway_aclose_closes_clients() -> None:
    runtime = SpyRuntimeClient()
    agent = PaginatedAgentClient([])
    gw = BedrockGateway(runtime_client=runtime, agent_client=agent)
    await gw.aclose()
    assert runtime.closed is True
    assert agent.closed is True


def test_live_gateway_missing_boto3_raises_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "boto3":
            raise ImportError("No module named 'boto3'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    cfg = Settings(mode="live", aws_region="us-east-1", knowledge_base_id="K8Z9M1Q2W3")
    with pytest.raises(BedrockConfigError, match="boto3 is required"):
        create_bedrock_gateway(cfg)


def test_live_gateway_configures_botocore_timeouts_and_single_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_configs: list[dict[str, Any]] = []
    client_calls: list[tuple[str, str, Any]] = []

    class FakeConfig:
        def __init__(self, **kwargs: Any) -> None:
            created_configs.append(kwargs)
            self.kwargs = kwargs

    def fake_boto3_client(service_name: str, *, region_name: str, config: Any) -> Any:
        client_calls.append((service_name, region_name, config))
        return SpyRuntimeClient() if service_name == "bedrock-runtime" else PaginatedAgentClient([])

    fake_botocore_config = SimpleNamespace(Config=FakeConfig)
    fake_botocore = SimpleNamespace(config=fake_botocore_config)
    fake_boto3 = SimpleNamespace(client=fake_boto3_client)

    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
    monkeypatch.setitem(sys.modules, "botocore.config", fake_botocore_config)

    cfg = Settings(mode="live", aws_region="us-west-2", knowledge_base_id="K8Z9M1Q2W3")
    gw = create_bedrock_gateway(cfg)
    assert isinstance(gw, BedrockGateway)
    assert created_configs == [
        {"connect_timeout": 10, "read_timeout": 60, "retries": {"max_attempts": 1}}
    ]
    assert [c[0] for c in client_calls] == ["bedrock-runtime", "bedrock-agent-runtime"]
    assert all(c[1] == "us-west-2" and isinstance(c[2], FakeConfig) for c in client_calls)
