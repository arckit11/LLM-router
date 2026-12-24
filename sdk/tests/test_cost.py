"""Pricing lookups and arithmetic."""

from datetime import date

import pytest

from llmobs import calculate_cost, cost, register_price


def per_million(model, **kwargs):
    return calculate_cost(model, 1_000_000, 0, **kwargs)


@pytest.mark.parametrize("model, like", [
    ("gpt-4o-2024-08-06", "gpt-4o"),
    ("gpt-4o-mini-2024-07-18", "gpt-4o-mini"),
    ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5"),
    ("claude-sonnet-4-20250514", "claude-sonnet-4"),
    ("anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5"),
    ("us.anthropic.claude-haiku-4-5-v1:0", "claude-haiku-4-5"),
    ("models/gemini-2.5-flash", "gemini-2.5-flash"),
    ("llama3.1:8b", "llama3"),
])
def test_variants_of_a_listed_model(model, like):
    assert cost._resolve_pricing(model) is cost.PRICES[like]


@pytest.mark.parametrize("model", ["gpt-6-sol-mini", "claude-sonnet-9", "gpt-4o-audio-preview", ""])
def test_a_different_model_is_not_priced_as_a_sibling(model):
    assert not cost.is_known_model(model)
    assert per_million(model) == 0


def test_cached_tokens_are_cheaper():
    # claude-sonnet-5-6: $2 input, $0.10 cache read, $2.50 cache write, $10 output
    value = calculate_cost("claude-sonnet-5-6", 1000, 100,
                           cached_tokens=400, cache_write_tokens=100)

    assert value == pytest.approx((500 * 2 + 400 * 0.10 + 100 * 2.50 + 100 * 10) / 1e6)


def test_long_prompts_move_to_the_higher_tier():
    assert calculate_cost("claude-haiku-5-5", 100_000, 0) == pytest.approx(0.01)
    assert calculate_cost("claude-haiku-5-5", 100_001, 0) == pytest.approx(100_001 * 0.5 / 1e6)


def test_announced_price_change_takes_effect_on_its_date():
    assert per_million("gemini-3.8-flash", on=date(2026, 12, 31)) == pytest.approx(0.75)
    assert per_million("gemini-3.8-flash", on=date(2027, 1, 1)) == pytest.approx(1.50)


def test_register_price(monkeypatch):
    monkeypatch.setattr(cost, "PRICES", dict(cost.PRICES))
    register_price("My-Model", 1, 2)

    assert calculate_cost("my-model", 1000, 1000) == pytest.approx(0.003)
