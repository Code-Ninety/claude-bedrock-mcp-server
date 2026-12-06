"""Decimal USD cost ledger with atomic budget reservation and reconciliation."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from claude_bedrock_mcp_server.exceptions import BedrockBudgetError, BedrockValidationError

_ONE_MILLION = Decimal("1000000")
_USD_QUANT = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPricing:
    """Per-1M-token USD rates for an AWS Bedrock Claude model family."""

    family: str
    input_per_1m: Decimal
    output_per_1m: Decimal


@dataclass(frozen=True)
class BudgetStatus:
    """Immutable session budget snapshot with Decimal USD strings."""

    max_session_usd: str
    spent_usd: str
    reserved_usd: str
    remaining_usd: str
    total_input_tokens: int
    total_output_tokens: int
    call_count: int

    def to_dict(self) -> dict[str, object]:
        """Serialize status into JSON-compatible dictionary."""
        return {
            "max_session_usd": self.max_session_usd,
            "spent_usd": self.spent_usd,
            "reserved_usd": self.reserved_usd,
            "remaining_usd": self.remaining_usd,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "call_count": self.call_count,
        }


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
    """Thread-safe atomic reservation and reconciliation ledger for USD session budgets."""

    def __init__(self, max_session_usd: Decimal) -> None:
        if max_session_usd <= Decimal("0"):
            raise BedrockValidationError("max_session_usd must be strictly positive.")
        self._max_session_usd = max_session_usd.quantize(_USD_QUANT, rounding=ROUND_HALF_UP)
        self._spent_usd = Decimal("0.000000")
        self._reserved_usd = Decimal("0.000000")
        self._reservations: dict[str, tuple[str, Decimal]] = {}
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._call_count = 0
        self._lock = threading.Lock()

    def reserve_budget(
        self,
        model_id: str,
        estimated_input_tokens: int,
        max_output_tokens: int,
    ) -> str:
        """Atomically hold worst-case call USD under lock so concurrent calls cannot overshoot."""
        if estimated_input_tokens < 0 or max_output_tokens < 0:
            raise BedrockValidationError("Token estimates must be non-negative.")
        pricing = resolve_model_pricing(model_id)
        est_cost = compute_decimal_cost(
            pricing, max(1, estimated_input_tokens), max(0, max_output_tokens)
        )
        with self._lock:
            committed = self._spent_usd + self._reserved_usd
            if committed + est_cost > self._max_session_usd:
                remaining = max(Decimal("0.000000"), self._max_session_usd - committed)
                raise BedrockBudgetError(
                    f"Budget reservation rejected: estimated call cost ${est_cost} USD "
                    f"exceeds remaining session budget ${remaining} USD "
                    f"(cap ${self._max_session_usd} USD)."
                )
            reservation_id = uuid.uuid4().hex
            self._reservations[reservation_id] = (model_id, est_cost)
            self._reserved_usd = (self._reserved_usd + est_cost).quantize(
                _USD_QUANT, rounding=ROUND_HALF_UP
            )
            return reservation_id

    def reconcile_reservation(
        self,
        reservation_id: str,
        actual_input_tokens: int,
        actual_output_tokens: int,
    ) -> Decimal:
        """Finalize a reservation using actual Bedrock token usage and return USD call cost."""
        with self._lock:
            entry = self._reservations.pop(reservation_id, None)
            if entry is None:
                raise BedrockValidationError(
                    f"Unknown or already finalized budget reservation '{reservation_id}'."
                )
            model_id, reserved_cost = entry
            self._reserved_usd = max(
                Decimal("0.000000"),
                (self._reserved_usd - reserved_cost).quantize(_USD_QUANT, rounding=ROUND_HALF_UP),
            )
            pricing = resolve_model_pricing(model_id)
            actual_cost = compute_decimal_cost(pricing, actual_input_tokens, actual_output_tokens)
            self._spent_usd = (self._spent_usd + actual_cost).quantize(
                _USD_QUANT, rounding=ROUND_HALF_UP
            )
            self._total_input_tokens += max(0, actual_input_tokens)
            self._total_output_tokens += max(0, actual_output_tokens)
            self._call_count += 1
            return actual_cost

    def release_reservation(self, reservation_id: str) -> Decimal:
        """Release an unused reservation back to the session budget on call failure."""
        with self._lock:
            entry = self._reservations.pop(reservation_id, None)
            if entry is None:
                return Decimal("0.000000")
            _, reserved_cost = entry
            self._reserved_usd = max(
                Decimal("0.000000"),
                (self._reserved_usd - reserved_cost).quantize(_USD_QUANT, rounding=ROUND_HALF_UP),
            )
            return reserved_cost

    def status(self) -> BudgetStatus:
        """Return typed BudgetStatus snapshot under lock."""
        with self._lock:
            remaining = max(
                Decimal("0.000000"),
                self._max_session_usd - self._spent_usd - self._reserved_usd,
            )
            return BudgetStatus(
                max_session_usd=str(self._max_session_usd),
                spent_usd=str(self._spent_usd),
                reserved_usd=str(self._reserved_usd),
                remaining_usd=str(remaining),
                total_input_tokens=self._total_input_tokens,
                total_output_tokens=self._total_output_tokens,
                call_count=self._call_count,
            )

    def snapshot(self) -> dict[str, object]:
        """Return immutable budget summary dictionary with stringified Decimal amounts."""
        return self.status().to_dict()
