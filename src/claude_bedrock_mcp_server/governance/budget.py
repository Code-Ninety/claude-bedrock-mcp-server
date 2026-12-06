"""Decimal USD cost ledger and pre-flight token budget enforcement."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from claude_bedrock_mcp_server.bedrock.models import TokenUsage
from claude_bedrock_mcp_server.exceptions import BedrockBudgetError, BedrockValidationError

_ONE_MILLION = Decimal("1000000")
_USD_QUANT = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPricing:
    """Per-1M-token USD rates for an AWS Bedrock Claude model family."""

    family: str
    input_per_1m: Decimal
    output_per_1m: Decimal


_CLAUDE_PRICING_TABLE: tuple[ModelPricing, ...] = (
    ModelPricing("claude-opus-4", Decimal("15.00"), Decimal("75.00")),
    ModelPricing("claude-sonnet-4", Decimal("3.00"), Decimal("15.00")),
    ModelPricing("claude-3-7-sonnet", Decimal("3.00"), Decimal("15.00")),
    ModelPricing("claude-3-5-sonnet", Decimal("3.00"), Decimal("15.00")),
    ModelPricing("claude-3-5-haiku", Decimal("0.80"), Decimal("4.00")),
    ModelPricing("claude-3-haiku", Decimal("0.25"), Decimal("1.25")),
)


def resolve_model_pricing(model_id: str) -> ModelPricing:
    """Resolve USD pricing for a Claude Bedrock model ID or inference profile."""
    normalized = model_id.strip().lower()
    if "anthropic.claude-" not in normalized:
        raise BedrockValidationError(
            f"Unsupported model_id '{model_id}'. Only Anthropic Claude Bedrock models are allowed."
        )
    for pricing in _CLAUDE_PRICING_TABLE:
        if pricing.family in normalized:
            return pricing
    raise BedrockValidationError(
        f"No FinOps pricing entry found for Claude model_id '{model_id}'."
    )


def compute_decimal_cost(pricing: ModelPricing, input_tokens: int, output_tokens: int) -> Decimal:
    """Compute exact USD cost using Decimal arithmetic without binary float rounding."""
    in_cost = (Decimal(max(0, input_tokens)) * pricing.input_per_1m) / _ONE_MILLION
    out_cost = (Decimal(max(0, output_tokens)) * pricing.output_per_1m) / _ONE_MILLION
    return (in_cost + out_cost).quantize(_USD_QUANT, rounding=ROUND_HALF_UP)


class BudgetLedger:
    """Thread-safe session USD budget gate and cumulative token usage tracker."""

    def __init__(self, max_session_usd: Decimal) -> None:
        if max_session_usd <= Decimal("0"):
            raise BedrockValidationError("max_session_usd must be strictly positive.")
        self._max_session_usd = max_session_usd.quantize(_USD_QUANT, rounding=ROUND_HALF_UP)
        self._spent_usd = Decimal("0.000000")
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._call_count = 0
        self._lock = threading.Lock()

    def check_preflight(
        self,
        *,
        model_id: str,
        prompt_text: str,
        max_output_tokens: int,
    ) -> Decimal:
        """Fail closed before calling AWS if worst-case call cost exceeds remaining budget."""
        pricing = resolve_model_pricing(model_id)
        est_input_tokens = max(1, math.ceil(len(prompt_text) / 4))
        est_cost = compute_decimal_cost(pricing, est_input_tokens, max_output_tokens)
        with self._lock:
            projected = self._spent_usd + est_cost
            if projected > self._max_session_usd:
                remaining = max(Decimal("0.000000"), self._max_session_usd - self._spent_usd)
                raise BedrockBudgetError(
                    f"Pre-flight budget exceeded: estimated call cost ${est_cost} USD "
                    f"exceeds remaining session budget ${remaining} USD "
                    f"(cap ${self._max_session_usd} USD)."
                )
        return est_cost

    def record_usage(self, *, model_id: str, usage: TokenUsage) -> Decimal:
        """Record actual token consumption and return Decimal USD call cost."""
        pricing = resolve_model_pricing(model_id)
        call_cost = compute_decimal_cost(pricing, usage.input_tokens, usage.output_tokens)
        with self._lock:
            self._spent_usd = (self._spent_usd + call_cost).quantize(
                _USD_QUANT, rounding=ROUND_HALF_UP
            )
            self._total_input_tokens += max(0, usage.input_tokens)
            self._total_output_tokens += max(0, usage.output_tokens)
            self._call_count += 1
        return call_cost

    def snapshot(self) -> dict[str, object]:
        """Return immutable budget summary with stringified Decimal amounts."""
        with self._lock:
            remaining = max(Decimal("0.000000"), self._max_session_usd - self._spent_usd)
            return {
                "max_session_usd": str(self._max_session_usd),
                "spent_usd": str(self._spent_usd),
                "remaining_usd": str(remaining),
                "total_input_tokens": self._total_input_tokens,
                "total_output_tokens": self._total_output_tokens,
                "call_count": self._call_count,
            }
