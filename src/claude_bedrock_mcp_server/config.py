"""Typed environment configuration and live-mode safety validation."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from claude_bedrock_mcp_server.claude_models import DEFAULT_MODEL_ID
from claude_bedrock_mcp_server.exceptions import BedrockConfigError

ExecutionMode = Literal["sandbox", "live"]

_PLACEHOLDER_MARKERS = (
    "changeme",
    "placeholder",
    "your-kb-id",
    "kb_id_here",
    "abcdefghij",
    "example",
    "replace-me",
    "dummy",
)
_CLAUDE_PREFIXES = (
    "anthropic.claude-",
    "us.anthropic.claude-",
    "eu.anthropic.claude-",
    "apac.anthropic.claude-",
    "au.anthropic.claude-",
    "ca.anthropic.claude-",
    "in.anthropic.claude-",
    "jp.anthropic.claude-",
    "global.anthropic.claude-",
)
_KB_ID_RE = re.compile(r"^[A-Z0-9]{10}$")
_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d+$")


def _looks_like_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return True
    if any(marker in normalized for marker in _PLACEHOLDER_MARKERS):
        return True
    return len(set(normalized)) == 1


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables with safe defaults."""

    model_config = SettingsConfigDict(
        env_prefix="BEDROCK_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    mode: ExecutionMode = "sandbox"
    aws_region: str = Field(default="us-east-1", validation_alias="AWS_REGION")
    knowledge_base_id: str | None = None
    default_model_id: str = Field(
        default=DEFAULT_MODEL_ID,
        validation_alias="BEDROCK_MODEL_ID",
    )
    guardrail_id: str | None = None
    guardrail_version: str = "DRAFT"

    max_session_usd: Decimal = Decimal("5.00")
    max_pages: int = Field(default=10, ge=1, le=50)
    # Claude 5 models think before they answer, and AWS counts that thinking in this limit.
    max_tokens: int = Field(default=4096, ge=1, le=8192)
    # Only sent to models that accept it, see claude_models.py.
    temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_base_delay_sec: float = Field(default=0.5, ge=0.0, le=30.0)
    audit_buffer_size: int = Field(default=1000, ge=10, le=50000)

    min_faithfulness_score: Decimal = Decimal("0.70")
    min_citation_coverage: Decimal = Decimal("0.80")
    fail_closed_on_eval: bool = False

    @field_validator("max_session_usd")
    @classmethod
    def _validate_positive_budget(cls, value: Decimal) -> Decimal:
        if value <= Decimal("0"):
            raise ValueError("BEDROCK_MAX_SESSION_USD must be strictly positive")
        return value

    @field_validator("min_faithfulness_score", "min_citation_coverage")
    @classmethod
    def _validate_unit_decimal(cls, value: Decimal) -> Decimal:
        if value < Decimal("0") or value > Decimal("1"):
            raise ValueError("Evaluation threshold must be between 0 and 1")
        return value

    @field_validator("default_model_id")
    @classmethod
    def _validate_claude_model_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(_CLAUDE_PREFIXES):
            raise ValueError(
                "BEDROCK_MODEL_ID must target an Anthropic Claude Bedrock model ID "
                "(anthropic.claude-* or regional inference profile)"
            )
        return cleaned

    def validate_for_live_mode(self) -> None:
        """Fail closed if live AWS Bedrock mode uses invalid or placeholder configuration."""
        if self.mode != "live":
            return
        if not _REGION_RE.match(self.aws_region.strip()):
            raise BedrockConfigError(
                f"Invalid AWS_REGION '{self.aws_region}' for live Bedrock execution."
            )
        if self.knowledge_base_id is not None:
            kb = self.knowledge_base_id.strip()
            if _looks_like_placeholder(kb) or not _KB_ID_RE.match(kb):
                raise BedrockConfigError(
                    "BEDROCK_KNOWLEDGE_BASE_ID must be a valid 10-character alphanumeric "
                    "AWS Bedrock Knowledge Base ID (placeholder values are rejected in live mode)."
                )
        if self.guardrail_id is not None:
            gr = self.guardrail_id.strip()
            if not gr or _looks_like_placeholder(gr):
                raise BedrockConfigError(
                    "BEDROCK_GUARDRAIL_ID contains a placeholder or empty value in live mode."
                )
            if not self.guardrail_version.strip():
                raise BedrockConfigError(
                    "BEDROCK_GUARDRAIL_VERSION is required when BEDROCK_GUARDRAIL_ID is set."
                )
