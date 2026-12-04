"""The one place that names LLM models.

When providers release or retire models, change this file only: defaults,
the seeded model list and the upgrade map all read from here. On startup the
seed service adds new models, marks the retired ones inactive and moves any
integration still pointing at a retired model to its replacement.

Checked against provider docs: December 2026.
"""

from __future__ import annotations

from typing import Any

# Default model per provider. The agent sends a screenshot every step, so the
# default is the provider's best balance of vision quality, speed and cost.
DEFAULT_MODELS: dict[str, str] = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-6.1-terra",
    "google": "gemini-3.8-flash",
}

DEFAULT_PROVIDER = "anthropic"
DEFAULT_MODEL = DEFAULT_MODELS[DEFAULT_PROVIDER]

# Models offered per provider. Prices are left empty rather than guessed:
# fill them in from the provider's pricing page if you want cost tracking.
CATALOG: dict[str, list[dict[str, Any]]] = {
    "anthropic": [
        {
            "name": "claude-sonnet-5-5",
            "display_name": "Claude Sonnet 5.5",
            "description": "Default for the phone agent: strong vision and reasoning at good speed",
            "max_tokens": 200000,
            "speed_tier": "fast",
            "quality_tier": "high",
        },
        {
            "name": "claude-haiku-5-5",
            "display_name": "Claude Haiku 5.5",
            "description": "Fastest, cheapest Claude: good for simple, repeated steps",
            "max_tokens": 200000,
            "speed_tier": "fast",
            "quality_tier": "medium",
        },
        {
            "name": "claude-opus-5-5",
            "display_name": "Claude Opus 5.5",
            "description": "Most capable Claude, for hard or unfamiliar screens",
            "max_tokens": 200000,
            "speed_tier": "medium",
            "quality_tier": "high",
        },
    ],
    "openai": [
        {
            "name": "gpt-6.1-terra",
            "display_name": "GPT-6.1 Terra",
            "description": "Fast, efficient model for visual reasoning and computer use",
            "max_tokens": 128000,
            "speed_tier": "fast",
            "quality_tier": "high",
        },
        {
            "name": "gpt-6.2-sol",
            "display_name": "GPT-6.2 Sol",
            "description": "OpenAI frontier model",
            "max_tokens": 128000,
            "speed_tier": "medium",
            "quality_tier": "high",
        },
    ],
    "google": [
        {
            "name": "gemini-3.8-flash",
            "display_name": "Gemini 3.8 Flash",
            "description": "Google's latest Flash model for agentic, multimodal tasks",
            "max_tokens": 1048576,
            "speed_tier": "fast",
            "quality_tier": "high",
        },
        {
            "name": "gemini-3.5-flash-lite",
            "display_name": "Gemini 3.5 Flash-Lite",
            "description": "Fastest, cheapest Gemini for high-volume simple steps",
            "max_tokens": 1048576,
            "speed_tier": "fast",
            "quality_tier": "medium",
        },
    ],
}

# Retired or superseded model -> replacement (same provider).
UPGRADES: dict[str, str] = {
    "claude-sonnet-4-5-20250929": "claude-sonnet-5-5",
    "claude-sonnet-4-20250514": "claude-sonnet-5-5",
    "claude-3-5-sonnet-20241022": "claude-sonnet-5-5",
    "claude-3-haiku-20240307": "claude-haiku-5-5",
    "gpt-4o": "gpt-6.1-terra",
    "gpt-4o-mini": "gpt-6.1-terra",
    "gemini-2.0-flash": "gemini-3.8-flash",
    "gemini-1.5-pro": "gemini-3.8-flash",
}


def default_model(provider: str | None) -> str:
    return DEFAULT_MODELS.get((provider or "").lower(), DEFAULT_MODEL)


def upgrade(model: str | None, provider: str | None = None) -> str:
    """Return a current model name for whatever was configured.

    Unknown names pass through unchanged (a newer model we don't list yet);
    retired names map to their replacement; empty falls back to the default.
    Accepts LiteLLM-style "provider/model" names too.
    """
    if not model:
        return default_model(provider)
    prefix, sep, bare = model.rpartition("/")
    replaced = UPGRADES.get(bare, bare)
    return f"{prefix}{sep}{replaced}"
