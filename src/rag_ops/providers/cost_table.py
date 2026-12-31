from __future__ import annotations

from decimal import Decimal

# USD per 1M tokens (approximate public list prices, used for demo telemetry only)
MODEL_PRICING_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    "mock-copilot-v1": (Decimal("0.0"), Decimal("0.0")),
    "google/gemini-2.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "google/gemini-2.0-flash-001": (Decimal("0.10"), Decimal("0.40")),
    "openai/gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    "openai/gpt-4.1-mini": (Decimal("0.40"), Decimal("1.60")),
    "deepseek/deepseek-chat": (Decimal("0.27"), Decimal("1.10")),
    "deepseek-chat": (Decimal("0.27"), Decimal("1.10")),
    "anthropic/claude-3.5-sonnet": (Decimal("3.00"), Decimal("15.00")),
}

_DEFAULT_FALLBACK_PRICING = (Decimal("0.20"), Decimal("0.80"))


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    mode: str = "",
) -> Decimal:
    if mode in {"mock", "ollama"}:
        return Decimal("0.000000")
    normalized = model.lower().strip()
    in_price, out_price = _DEFAULT_FALLBACK_PRICING
    for key, pricing in MODEL_PRICING_PER_1M.items():
        if normalized == key or key in normalized:
            in_price, out_price = pricing
            break
    cost = (
        Decimal(max(0, prompt_tokens)) * in_price + Decimal(max(0, completion_tokens)) * out_price
    ) / Decimal("1000000")
    return cost.quantize(Decimal("0.000001"))
