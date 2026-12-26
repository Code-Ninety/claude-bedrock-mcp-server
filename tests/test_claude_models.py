"""Tests for the model table: default model, AWS prices and accepted request fields."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from claude_bedrock_mcp_server.bedrock.client import BedrockGateway
from claude_bedrock_mcp_server.bedrock.sandbox import (
    SandboxBedrockAgentRuntime,
    SandboxBedrockRuntime,
)
from claude_bedrock_mcp_server.claude_models import (
    DEFAULT_MODEL_ID,
    RETIRED_FAMILIES,
    find_model,
    parse_model_id,
)
from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.dependencies import ServerDependencies
from claude_bedrock_mcp_server.exceptions import BedrockValidationError
from claude_bedrock_mcp_server.governance.budget import (
    BudgetLedger,
    compute_decimal_cost,
    resolve_model_pricing,
)
from claude_bedrock_mcp_server.runtime import execute_converse, execute_grounded_rag

# AWS price list for Amazon Bedrock, us-east-1, published 2026-12-22, USD per 1M tokens:
# base model ID, then input and output for the global profile, then for the regional one.
AWS_PRICES = [
    ("anthropic.claude-fable-5-2", "8.00", "40.00", "8.80", "44.00"),
    ("anthropic.claude-fable-5-1", "10.00", "50.00", "11.00", "55.00"),
    ("anthropic.claude-fable-5", "10.00", "50.00", "11.00", "55.00"),
    ("anthropic.claude-mythos-5-2", "8.00", "40.00", "8.80", "44.00"),
    ("anthropic.claude-mythos-5-1", "10.00", "50.00", "11.00", "55.00"),
    ("anthropic.claude-opus-5-6", "4.00", "20.00", "4.40", "22.00"),
    ("anthropic.claude-opus-5-5", "4.00", "20.00", "4.40", "22.00"),
    ("anthropic.claude-opus-5", "5.00", "25.00", "5.50", "27.50"),
    ("anthropic.claude-opus-4-8", "5.00", "25.00", "5.50", "27.50"),
    ("anthropic.claude-opus-4-7", "5.00", "25.00", "5.50", "27.50"),
    ("anthropic.claude-opus-4-6-v1", "5.00", "25.00", "5.50", "27.50"),
    ("anthropic.claude-opus-4-5-20251101-v1:0", "5.00", "25.00", "5.50", "27.50"),
    ("anthropic.claude-sonnet-5-6", "2.00", "10.00", "2.20", "11.00"),
    ("anthropic.claude-sonnet-5-5", "2.00", "10.00", "2.20", "11.00"),
    ("anthropic.claude-sonnet-5", "2.00", "10.00", "2.20", "11.00"),
    ("anthropic.claude-sonnet-4-6", "3.00", "15.00", "3.30", "16.50"),
    ("anthropic.claude-sonnet-4-5-20250929-v1:0", "3.00", "15.00", "3.30", "16.50"),
    ("anthropic.claude-haiku-5-5", "0.10", "0.50", "0.11", "0.55"),
    ("anthropic.claude-haiku-4-5-20251001-v1:0", "1.00", "5.00", "1.10", "5.50"),
]

TAKES_TEMPERATURE = [
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
    "global.anthropic.claude-opus-4-5-20251101-v1:0",
    "eu.anthropic.claude-opus-4-6-v1",
    "jp.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "global.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
]
REFUSES_TEMPERATURE = [
    "global.anthropic.claude-opus-4-7",
    "us.anthropic.claude-opus-4-8",
    "eu.anthropic.claude-opus-5",
    "global.anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-6",
    "au.anthropic.claude-sonnet-5",
    "ca.anthropic.claude-sonnet-5-5",
    DEFAULT_MODEL_ID,
    "in.anthropic.claude-haiku-5-5",
    "global.anthropic.claude-fable-5-2",
]


class RecordingRuntime(SandboxBedrockRuntime):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return super().converse(**kwargs)


def _deps(runtime: RecordingRuntime) -> ServerDependencies:
    deps = ServerDependencies.from_settings(Settings(mode="sandbox"))
    deps.gateway = BedrockGateway(
        runtime_client=runtime, agent_client=SandboxBedrockAgentRuntime()
    )
    return deps


def test_default_model_is_current_priced_and_callable_from_the_default_region() -> None:
    cfg = Settings()
    assert cfg.default_model_id == DEFAULT_MODEL_ID == "us.anthropic.claude-sonnet-5-6"
    assert cfg.aws_region == "us-east-1"
    model = find_model(cfg.default_model_id)
    assert model is not None
    assert model.family not in RETIRED_FAMILIES


@pytest.mark.parametrize(
    ("base_id", "global_in", "global_out", "regional_in", "regional_out"), AWS_PRICES
)
def test_prices_match_the_aws_price_list(
    base_id: str, global_in: str, global_out: str, regional_in: str, regional_out: str
) -> None:
    worldwide = resolve_model_pricing(f"global.{base_id}")
    assert (worldwide.input_per_1m, worldwide.output_per_1m) == (
        Decimal(global_in),
        Decimal(global_out),
    )
    for model_id in (f"us.{base_id}", f"eu.{base_id}", base_id):
        regional = resolve_model_pricing(model_id)
        assert (regional.input_per_1m, regional.output_per_1m) == (
            Decimal(regional_in),
            Decimal(regional_out),
        )


def test_opus_4_1_has_no_regional_surcharge() -> None:
    pricing = resolve_model_pricing("us.anthropic.claude-opus-4-1-20250805-v1:0")
    assert (pricing.input_per_1m, pricing.output_per_1m) == (Decimal("15.00"), Decimal("75.00"))


def test_haiku_5_5_costs_more_when_the_prompt_is_over_100k_tokens() -> None:
    worldwide = resolve_model_pricing("global.anthropic.claude-haiku-5-5")
    assert compute_decimal_cost(worldwide, 100_000, 1_000) == Decimal("0.010500")
    assert compute_decimal_cost(worldwide, 100_001, 1_000) == Decimal("0.052501")
    regional = resolve_model_pricing("us.anthropic.claude-haiku-5-5")
    assert compute_decimal_cost(regional, 200_000, 10_000) == Decimal("0.137500")


@pytest.mark.parametrize(
    ("model_id", "family", "is_global"),
    [
        ("anthropic.claude-opus-4-20250514-v1:0", "claude-opus-4", False),
        ("us.anthropic.claude-3-5-sonnet-20241022-v2:0", "claude-3-5-sonnet", False),
        (
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
            "global.anthropic.claude-opus-4-6-v1",
            "claude-opus-4-6",
            True,
        ),
        (
            "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-haiku-5-5",
            "claude-haiku-5-5",
            False,
        ),
    ],
)
def test_model_ids_are_taken_apart(model_id: str, family: str, is_global: bool) -> None:
    reference = parse_model_id(model_id)
    assert reference is not None
    assert (reference.family, reference.is_global) == (family, is_global)


@pytest.mark.parametrize("family", sorted(RETIRED_FAMILIES))
def test_retired_models_are_refused_with_the_reason(family: str) -> None:
    ledger = BudgetLedger(max_session_usd=Decimal("5"))
    with pytest.raises(BedrockValidationError, match="AWS no longer offers"):
        ledger.reserve_budget(f"us.anthropic.{family}-20250514-v1:0", 10, 10)


@pytest.mark.parametrize(
    "model_id", ["global.anthropic.claude-sonnet-5-9", "us.anthropic.claude-opus-4-9"]
)
def test_unknown_version_never_gets_the_price_of_an_older_one(model_id: str) -> None:
    with pytest.raises(BedrockValidationError, match="No FinOps pricing entry"):
        resolve_model_pricing(model_id)


@pytest.mark.parametrize("model_id", TAKES_TEMPERATURE)
async def test_temperature_sent_to_models_that_take_it(model_id: str) -> None:
    runtime = RecordingRuntime()
    payload, _ = await execute_converse(
        _deps(runtime), prompt="Hello", model_id=model_id, max_tokens=100, temperature=0.4
    )
    assert runtime.calls[0]["inferenceConfig"] == {"maxTokens": 100, "temperature": 0.4}
    assert "ignored_parameters" not in payload


@pytest.mark.parametrize("model_id", REFUSES_TEMPERATURE)
async def test_temperature_left_out_for_models_that_refuse_it(model_id: str) -> None:
    runtime = RecordingRuntime()
    deps = _deps(runtime)
    asked, _ = await execute_converse(
        deps, prompt="Hello", model_id=model_id, max_tokens=100, temperature=0.4
    )
    not_asked, _ = await execute_converse(deps, prompt="Hello", model_id=model_id, max_tokens=100)
    assert [call["inferenceConfig"] for call in runtime.calls] == [{"maxTokens": 100}] * 2
    assert asked["ignored_parameters"] == ["temperature"]
    assert "ignored_parameters" not in not_asked


async def test_gateway_sends_no_temperature_to_a_model_it_does_not_know() -> None:
    runtime = RecordingRuntime()
    gateway = BedrockGateway(runtime_client=runtime, agent_client=SandboxBedrockAgentRuntime())
    await gateway.converse_claude(model_id="global.anthropic.claude-sonnet-9", prompt="Hello")
    assert "temperature" not in runtime.calls[0]["inferenceConfig"]


async def test_thinking_is_not_part_of_the_answer_and_rag_says_why_it_stopped() -> None:
    class ThinkingRuntime(SandboxBedrockRuntime):
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            response = super().converse(**kwargs)
            thinking = {"reasoningContent": {"reasoningText": {"text": "private"}}}
            response["output"]["message"]["content"].insert(0, thinking)
            return response

    deps = ServerDependencies.from_settings(Settings(mode="sandbox"))
    deps.gateway = BedrockGateway(
        runtime_client=ThinkingRuntime(), agent_client=SandboxBedrockAgentRuntime()
    )
    payload, _ = await execute_grounded_rag(deps, query="How are KMS keys rotated?")
    assert "private" not in payload["answer"]
    assert payload["evaluation"]["passed"] is True
    assert payload["stop_reason"] == "end_turn"
