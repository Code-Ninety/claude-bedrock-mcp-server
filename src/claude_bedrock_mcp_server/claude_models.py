"""The one table of Claude models: price, regional surcharge and accepted request fields.

To add a model, add one line here. Everything else reads this table.

Prices: AWS price list for Amazon Bedrock (AmazonBedrockFoundationModels, published
2026-12-22), on-demand, USD per 1 million tokens, `global.` profiles, read 2026-12-27:
https://aws.amazon.com/bedrock/pricing/
Request fields: AWS model cards and Anthropic's list of removed parameters, read 2026-12-27:
https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards-anthropic.html
https://platform.claude.com/docs/en/about-claude/model-deprecations
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

# Sonnet with the longest guaranteed life on Bedrock: not switched off before 2027-12-21.
DEFAULT_MODEL_ID = "us.anthropic.claude-sonnet-5-6"

# AWS adds 10 percent to calls that stay in one geography or region. `global.` has no surcharge.
REGIONAL_FACTOR = Decimal("1.1")


@dataclass(frozen=True)
class LongPromptRates:
    """Rates for the whole call once its prompt is longer than `above_tokens`."""

    above_tokens: int
    input_per_1m: Decimal
    output_per_1m: Decimal


@dataclass(frozen=True)
class ClaudeModel:
    """What the server has to know about one Claude model on Amazon Bedrock."""

    family: str
    input_per_1m: Decimal
    output_per_1m: Decimal
    accepts_temperature: bool = False
    regional_surcharge: bool = True
    long_prompt: LongPromptRates | None = None


@dataclass(frozen=True)
class ModelReference:
    """A Bedrock model ID, inference profile ID or ARN taken apart."""

    family: str
    is_global: bool


def _model(
    family: str,
    input_usd: str,
    output_usd: str,
    *,
    accepts_temperature: bool = False,
    regional_surcharge: bool = True,
    long_prompt: LongPromptRates | None = None,
) -> ClaudeModel:
    return ClaudeModel(
        family=family,
        input_per_1m=Decimal(input_usd),
        output_per_1m=Decimal(output_usd),
        accepts_temperature=accepts_temperature,
        regional_surcharge=regional_surcharge,
        long_prompt=long_prompt,
    )


# Claude 4.7 and later refuse a temperature, so only the older models get one.
_MODELS: dict[str, ClaudeModel] = {
    model.family: model
    for model in (
        _model("claude-fable-5-2", "8.00", "40.00"),
        _model("claude-fable-5-1", "10.00", "50.00"),
        _model("claude-fable-5", "10.00", "50.00"),
        _model("claude-mythos-5-2", "8.00", "40.00"),
        _model("claude-mythos-5-1", "10.00", "50.00"),
        _model("claude-opus-5-6", "4.00", "20.00"),
        _model("claude-opus-5-5", "4.00", "20.00"),
        _model("claude-opus-5", "5.00", "25.00"),
        _model("claude-opus-4-8", "5.00", "25.00"),
        _model("claude-opus-4-7", "5.00", "25.00"),
        _model("claude-opus-4-6", "5.00", "25.00", accepts_temperature=True),
        _model("claude-opus-4-5", "5.00", "25.00", accepts_temperature=True),
        _model(
            "claude-opus-4-1",
            "15.00",
            "75.00",
            accepts_temperature=True,
            regional_surcharge=False,
        ),
        _model("claude-sonnet-5-6", "2.00", "10.00"),
        _model("claude-sonnet-5-5", "2.00", "10.00"),
        _model("claude-sonnet-5", "2.00", "10.00"),
        _model("claude-sonnet-4-6", "3.00", "15.00", accepts_temperature=True),
        _model("claude-sonnet-4-5", "3.00", "15.00", accepts_temperature=True),
        _model(
            "claude-haiku-5-5",
            "0.10",
            "0.50",
            long_prompt=LongPromptRates(100_000, Decimal("0.50"), Decimal("2.50")),
        ),
        _model("claude-haiku-4-5", "1.00", "5.00", accepts_temperature=True),
    )
}

# Priced by version 1.1 and no longer offered by AWS. Kept only to say so in the error.
RETIRED_FAMILIES = frozenset(
    {
        "claude-opus-4",
        "claude-sonnet-4",
        "claude-3-7-sonnet",
        "claude-3-5-sonnet",
        "claude-3-5-haiku",
        "claude-3-haiku",
    }
)

# [geography.]anthropic.<family>[-date][-v1][:0], alone or at the end of an ARN
_MODEL_ID_RE = re.compile(
    r"(?:^|/)(?:(?P<geography>[a-z-]+)\.)?anthropic\."
    r"(?P<family>claude-[a-z0-9-]+?)(?:-\d{8})?(?:-v\d+)?(?::[a-z0-9]+)*$"
)


def parse_model_id(model_id: str) -> ModelReference | None:
    """Take a Bedrock Claude model ID apart, or return None if it is not one."""
    match = _MODEL_ID_RE.search(model_id.strip().lower())
    if match is None:
        return None
    return ModelReference(family=match["family"], is_global=match["geography"] == "global")


def find_model(model_id: str) -> ClaudeModel | None:
    """Return the table entry for a model ID. Only an exact family match counts."""
    reference = parse_model_id(model_id)
    return _MODELS.get(reference.family) if reference else None


def _accepts_temperature(model_id: str) -> bool:
    model = find_model(model_id)
    return model is not None and model.accepts_temperature


def inference_config(model_id: str, max_tokens: int, temperature: float) -> dict[str, Any]:
    """Build Converse's `inferenceConfig` with only the fields the model accepts.

    A model that is not in the table gets no temperature, because leaving it out is always valid.
    """
    config: dict[str, Any] = {"maxTokens": max_tokens}
    if _accepts_temperature(model_id):
        config["temperature"] = temperature
    return config


def ignored_parameters(model_id: str, *, temperature: float | None) -> dict[str, list[str]]:
    """Name the parameters a caller asked for that the model does not take, for the result."""
    if temperature is None or _accepts_temperature(model_id):
        return {}
    return {"ignored_parameters": ["temperature"]}
