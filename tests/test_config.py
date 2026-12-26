"""Tests for typed configuration and live-mode fail-closed validation."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from claude_bedrock_mcp_server.config import Settings
from claude_bedrock_mcp_server.exceptions import BedrockConfigError


def test_sandbox_defaults_are_safe() -> None:
    cfg = Settings()
    assert cfg.mode == "sandbox"
    assert cfg.max_session_usd == Decimal("5.00")
    assert cfg.max_pages == 10
    cfg.validate_for_live_mode()


@pytest.mark.parametrize(
    "bad_kb",
    ["ABCDEFGHIJ", "changeme", "your-kb-id", "KB_ID_HERE", "0000000000", "short"],
)
def test_live_mode_rejects_placeholder_or_invalid_kb_id(bad_kb: str) -> None:
    cfg = Settings(mode="live", aws_region="us-east-1", knowledge_base_id=bad_kb)
    with pytest.raises(BedrockConfigError, match="BEDROCK_KNOWLEDGE_BASE_ID"):
        cfg.validate_for_live_mode()


def test_live_mode_rejects_invalid_aws_region() -> None:
    cfg = Settings(mode="live", aws_region="not_a_region", knowledge_base_id="K8Z9M1Q2W3")
    with pytest.raises(BedrockConfigError, match="AWS_REGION"):
        cfg.validate_for_live_mode()


def test_live_mode_rejects_placeholder_guardrail_id() -> None:
    cfg = Settings(
        mode="live",
        aws_region="us-east-1",
        knowledge_base_id="K8Z9M1Q2W3",
        guardrail_id="placeholder-guardrail",
    )
    with pytest.raises(BedrockConfigError, match="BEDROCK_GUARDRAIL_ID"):
        cfg.validate_for_live_mode()


def test_live_mode_accepts_valid_aws_identifiers() -> None:
    cfg = Settings(
        mode="live",
        aws_region="eu-central-1",
        knowledge_base_id="K8Z9M1Q2W3",
        guardrail_id="gr-prod-019283",
        guardrail_version="2",
    )
    cfg.validate_for_live_mode()


@pytest.mark.parametrize("geography", ["global", "us", "eu", "apac", "au", "ca", "in", "jp"])
def test_inference_profiles_of_every_geography_accepted(geography: str) -> None:
    model_id = f"{geography}.anthropic.claude-haiku-5-5"
    assert Settings(default_model_id=model_id).default_model_id == model_id


def test_non_claude_model_id_rejected() -> None:
    with pytest.raises(ValidationError, match="Anthropic Claude"):
        Settings(default_model_id="amazon.titan-text-express-v1")


@pytest.mark.parametrize("bad_budget", [Decimal("0"), Decimal("-1.50")])
def test_non_positive_budget_rejected(bad_budget: Decimal) -> None:
    with pytest.raises(ValidationError, match="strictly positive"):
        Settings(max_session_usd=bad_budget)
