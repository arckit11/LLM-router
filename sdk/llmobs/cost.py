"""Token-to-cost calculator for popular LLM models.

Prices are **USD per 1 million tokens**, standard (non-batch) tier.

Sources, read on 2026-12-25:

* Anthropic: https://platform.claude.com/docs/en/about-claude/pricing
* OpenAI:    https://developers.openai.com/api/docs/pricing
* Google:    https://cloud.google.com/vertex-ai/generative-ai/pricing
  (Vertex AI list prices; the model IDs are derived from the display names)

Entries under "Unverified" are older models that were not on those pages and
keep the values this project already had.  Use :func:`register_price` to add a
model or to override a price, for example a negotiated rate.

An unknown model costs ``0.0`` and logs one warning, so observability never
breaks the application.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Dict, Optional, Set

logger = logging.getLogger("llmobs.cost")


@dataclass(frozen=True)
class Price:
    """USD per 1M tokens.

    ``cache_read`` / ``cache_write`` default to the input price.  Requests with
    more than ``long_above`` input tokens are billed entirely at ``long``.
    A list price that changes on a known date is given as ``then``.
    """

    input: float
    output: float
    cache_read: Optional[float] = None
    cache_write: Optional[float] = None
    long_above: Optional[int] = None
    long: Optional["Price"] = None
    changes_on: Optional[date] = None
    then: Optional["Price"] = None


def _openai_long(inp: float, out: float, cached: float, long_in: float,
                 long_cached: float, long_out: float) -> Price:
    return Price(inp, out, cached, long_above=272_000,
                 long=Price(long_in, long_out, long_cached))


def _gemini_flash_promo() -> Price:
    return Price(0.75, 3.75, 0.075, changes_on=date(2027, 1, 1),
                 then=Price(1.50, 7.50, 0.15))


_HAIKU_5_5 = Price(0.10, 0.50, 0.01, 0.125, long_above=100_000,
                   long=Price(0.50, 2.50, 0.05, 0.625))
_OPUS_5X = Price(4, 20, 0.20, 5)
_OPUS_4X = Price(5, 25, 0.50, 6.25)
_OPUS_OLD = Price(15, 75, 1.50, 18.75)
_SONNET_5X = Price(2, 10, 0.10, 2.50)
_SONNET_4X = Price(3, 15, 0.30, 3.75)
_FABLE_5_1 = Price(10, 50, 0.25, 12.50)
_ASTRA = _openai_long(8, 40, 0.40, 16, 0.80, 60)
_SOL_6 = _openai_long(2, 10, 0.10, 4, 0.20, 15)

PRICES: Dict[str, Price] = {
    # Anthropic --------------------------------------------------------
    "claude-fable-5-2": Price(8, 40, 0.20, 10),
    "claude-fable-5-1": _FABLE_5_1,
    "claude-fable-5": Price(10, 50, 1.00, 12.50),
    "claude-mythos-5-2": Price(8, 40, 0.20, 10),
    "claude-mythos-5-1": _FABLE_5_1,
    "claude-mythos-5": Price(10, 50, 1.00, 12.50),
    "claude-opus-5-6": _OPUS_5X,
    "claude-opus-5-5": _OPUS_5X,
    "claude-opus-5": _OPUS_4X,
    "claude-opus-4-8": _OPUS_4X,
    "claude-opus-4-7": _OPUS_4X,
    "claude-opus-4-6": _OPUS_4X,
    "claude-opus-4-5": _OPUS_4X,
    "claude-opus-4-1": _OPUS_OLD,
    "claude-opus-4": _OPUS_OLD,
    "claude-sonnet-5-6": _SONNET_5X,
    "claude-sonnet-5-5": _SONNET_5X,
    "claude-sonnet-5": Price(2, 10, 0.20, 2.50),
    "claude-sonnet-4-6": _SONNET_4X,
    "claude-sonnet-4-5": _SONNET_4X,
    "claude-sonnet-4": _SONNET_4X,
    "claude-haiku-5-5": _HAIKU_5_5,
    "claude-haiku-4-5": Price(1, 5, 0.10, 1.25),
    # OpenAI -----------------------------------------------------------
    "gpt-6.3-astra": _ASTRA,
    "gpt-6.2-astra": _ASTRA,
    "gpt-6-astra": _openai_long(10, 50, 1.00, 20, 2.00, 75),
    "gpt-6.2-sol": _SOL_6,
    "gpt-6.1-sol": _SOL_6,
    "gpt-6-sol": _openai_long(2, 10, 0.20, 4, 0.40, 15),
    "gpt-6.1-terra": _openai_long(1, 5, 0.05, 2, 0.10, 7.50),
    "gpt-6-luna": _openai_long(0.10, 0.50, 0.01, 0.20, 0.02, 0.75),
    "gpt-5.6-sol": _openai_long(5, 30, 0.50, 10, 1.00, 45),
    "gpt-5.6-terra": _openai_long(2, 12, 0.20, 4, 0.40, 18),
    "gpt-5.6-luna": _openai_long(0.20, 1.20, 0.02, 0.40, 0.04, 1.80),
    "gpt-5.5": _openai_long(5, 30, 0.50, 10, 1.00, 45),
    "gpt-5.5-pro": Price(30, 180, long_above=272_000, long=Price(60, 270)),
    "gpt-5.4": _openai_long(2.50, 15, 0.25, 5, 0.50, 22.50),
    "gpt-5.4-pro": Price(30, 180, long_above=272_000, long=Price(60, 270)),
    "gpt-5.4-mini": Price(0.75, 4.50, 0.075),
    "gpt-5.4-nano": Price(0.20, 1.25, 0.02),
    "gpt-5.2": Price(1.75, 14, 0.175),
    "gpt-5.2-pro": Price(21, 168),
    "gpt-5.1": Price(1.25, 10, 0.125),
    "gpt-4.1": Price(2.00, 8.00, 0.50),
    "gpt-4.1-mini": Price(0.40, 1.60, 0.10),
    "gpt-4o": Price(2.50, 10.00, 1.25),
    "gpt-4o-mini": Price(0.15, 0.60, 0.075),
    "text-embedding-3-small": Price(0.02, 0),
    "text-embedding-3-large": Price(0.13, 0),
    "text-embedding-ada-002": Price(0.10, 0),
    # Google -----------------------------------------------------------
    "gemini-3.8-flash": _gemini_flash_promo(),
    "gemini-3.7-flash": _gemini_flash_promo(),
    "gemini-3.6-flash": _gemini_flash_promo(),
    "gemini-3.5-flash": Price(1.50, 9.00, 0.15),
    "gemini-3.5-flash-lite": Price(0.30, 2.50, 0.03),
    "gemini-3.1-pro-preview": Price(2, 12, 0.20, long_above=200_000,
                                    long=Price(4, 18, 0.40)),
    "gemini-3.1-flash-lite": Price(0.25, 1.50, 0.025),
    "gemini-2.5-pro": Price(1.25, 10, 0.125, long_above=200_000,
                            long=Price(2.50, 15, 0.25)),
    "gemini-2.5-flash": Price(0.30, 2.50, 0.03),
    "gemini-2.5-flash-lite": Price(0.10, 0.40, 0.01),
    "gemini-2.0-flash": Price(0.15, 0.60),
    "gemini-2.0-flash-lite": Price(0.075, 0.30),
    # Unverified (older models, previous values of this project) -------
    "gpt-4-turbo": Price(10, 30),
    "gpt-3.5-turbo": Price(0.50, 1.50),
    "claude-3-5-sonnet": Price(3, 15),
    "claude-3-haiku": Price(0.25, 1.25),
    "claude-3-opus": Price(15, 75),
    "gemini-1.5-pro": Price(1.25, 5.00),
    "gemini-1.5-flash": Price(0.075, 0.30),
    "llama3": Price(0.05, 0.08),
    "mixtral": Price(0.24, 0.24),
}

# What may follow a listed ID and still be the same model: a release date or
# version.  Anything else ("gpt-6-sol-mini") is a different model, and it is
# better to report it as unknown than to price it as its bigger sibling.
_VERSION_SUFFIX = re.compile(
    r"^([-@](\d{4}-\d{2}-\d{2}|\d{8}|\d{3,4}|latest))?(-v\d+(:\d+)?)?$"
)
# Open-weight families come with arbitrary size / tuning suffixes.
_FAMILY_PREFIXES = ("llama3", "mixtral")
_PROVIDER_PREFIX = re.compile(r"^(.*/|([a-z]{2}\.)?(anthropic|openai|google)\.)")

_warned_models: Set[str] = set()


def register_price(
    model: str,
    input_per_million: float,
    output_per_million: float,
    *,
    cache_read_per_million: Optional[float] = None,
    cache_write_per_million: Optional[float] = None,
) -> None:
    """Add a model, or override a listed price."""
    PRICES[model.strip().lower()] = Price(
        input_per_million, output_per_million,
        cache_read_per_million, cache_write_per_million,
    )


def _resolve_pricing(model: str) -> Optional[Price]:
    key = model.strip().lower()
    for name in (key, _PROVIDER_PREFIX.sub("", key)):
        if name in PRICES:
            return PRICES[name]
        # Longest first, so "gpt-4o-mini-..." is not taken for "gpt-4o".
        for candidate in sorted(PRICES, key=len, reverse=True):
            if not name.startswith(candidate):
                continue
            rest = name[len(candidate):]
            if candidate in _FAMILY_PREFIXES or _VERSION_SUFFIX.match(rest):
                return PRICES[candidate]
    return None


def is_known_model(model: str) -> bool:
    return _resolve_pricing(model) is not None


def calculate_cost(
    model: str,
    tokens_in: int,
    tokens_out: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
    *,
    on: Optional[date] = None,
) -> float:
    """Estimate the USD cost of a single LLM call.

    Args:
        model: Model identifier.  A dated or versioned variant of a listed ID
               (``"gpt-4o-2024-08-06"``) is priced as that model.
        tokens_in: All input tokens, *including* cached and cache-write ones.
        tokens_out: Output tokens.
        cached_tokens: How many input tokens were read from a prompt cache.
        cache_write_tokens: How many input tokens were written to one.
        on: Date of the call, for prices that change.  Defaults to today.

    Returns:
        Estimated cost in USD, or ``0.0`` for unknown models.
    """
    price = _resolve_pricing(model)
    if price is None:
        if model and model not in _warned_models and (tokens_in or tokens_out):
            _warned_models.add(model)
            logger.warning(
                "No price for model %r; recording cost 0. "
                "Add one with llmobs.register_price().", model,
            )
        return 0.0

    if price.changes_on and price.then and (on or date.today()) >= price.changes_on:
        price = price.then
    if price.long and price.long_above and tokens_in > price.long_above:
        price = price.long

    cache_read = price.input if price.cache_read is None else price.cache_read
    cache_write = price.input if price.cache_write is None else price.cache_write
    uncached = max(tokens_in - cached_tokens - cache_write_tokens, 0)
    return (
        uncached * price.input
        + cached_tokens * cache_read
        + cache_write_tokens * cache_write
        + tokens_out * price.output
    ) / 1_000_000
