"""Decimal USD cost ledger with atomic budget reservation and reconciliation."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from claude_bedrock_mcp_server.claude_models import (
    REGIONAL_FACTOR,
    RETIRED_FAMILIES,
    LongPromptRates,
    find_model,
    parse_model_id,
)
from claude_bedrock_mcp_server.exceptions import BedrockBudgetError, BedrockValidationError

_ONE_MILLION = Decimal("1000000")
_USD_QUANT = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPricing:
    """Per-1M-token USD rates for one Claude model as it is called."""

    family: str
    input_per_1m: Decimal
    output_per_1m: Decimal
    long_prompt: LongPromptRates | None = None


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


def resolve_model_pricing(model_id: str) -> ModelPricing:
    """Return the USD rates for a model ID, with the AWS surcharge for regional profiles."""
    reference = parse_model_id(model_id)
    if reference is None:
        raise BedrockValidationError(
            f"Unsupported model_id '{model_id}'. Only Anthropic Claude Bedrock models are allowed.",
            client_reason="The model ID is not a Claude model on Amazon Bedrock.",
        )
    if reference.family in RETIRED_FAMILIES:
        reason = f"AWS no longer offers {reference.family}. Choose a current Claude model."
        raise BedrockValidationError(f"{reason} (model_id '{model_id}')", client_reason=reason)
    model = find_model(model_id)
    if model is None:
        raise BedrockValidationError(
            f"No FinOps pricing entry found for Claude model_id '{model_id}'.",
            client_reason=(
                "This server has no price for that Claude model, so it cannot apply the cost limit."
            ),
        )
    surcharged = model.regional_surcharge and not reference.is_global
    factor = REGIONAL_FACTOR if surcharged else Decimal("1")
    long_prompt = model.long_prompt
    return ModelPricing(
        family=model.family,
        input_per_1m=model.input_per_1m * factor,
        output_per_1m=model.output_per_1m * factor,
        long_prompt=long_prompt
        and LongPromptRates(
            above_tokens=long_prompt.above_tokens,
            input_per_1m=long_prompt.input_per_1m * factor,
            output_per_1m=long_prompt.output_per_1m * factor,
        ),
    )


def compute_decimal_cost(pricing: ModelPricing, input_tokens: int, output_tokens: int) -> Decimal:
    """Compute exact USD cost using Decimal arithmetic without binary float rounding."""
    rates: ModelPricing | LongPromptRates = pricing
    if pricing.long_prompt is not None and input_tokens > pricing.long_prompt.above_tokens:
        rates = pricing.long_prompt
    in_cost = (Decimal(max(0, input_tokens)) * rates.input_per_1m) / _ONE_MILLION
    out_cost = (Decimal(max(0, output_tokens)) * rates.output_per_1m) / _ONE_MILLION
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
