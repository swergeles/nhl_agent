"""Strategic Gemini model registry and generation config helpers.

Routes fast extraction, routing, safety-judge, and history-compaction tasks to
``FAST_MODEL`` and higher-complexity reasoning/writing/critique tasks to
``REASONING_MODEL``. Never passes ``thinking_budget`` or ``"minimal"`` (both
rejected by Gemini 4 endpoints).
"""

from __future__ import annotations

import os
from typing import Literal

from google.adk.models.google_llm import Gemini
from google.genai import types

DEFAULT_FAST_MODEL = "gemini-4-hydrogen"
DEFAULT_REASONING_MODEL = "gemini-4-neon"

FAST_MODEL: str = os.getenv("FAST_MODEL", DEFAULT_FAST_MODEL)
REASONING_MODEL: str = os.getenv("REASONING_MODEL", DEFAULT_REASONING_MODEL)

ModelTier = Literal["fast", "reasoning", "custom"]
AllowedThinkingLevel = Literal["low", "medium", "high"]

_ALLOWED_THINKING_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})

MODEL_TIER_METADATA: dict[ModelTier, dict[str, str]] = {
    "fast": {
        "tier": "fast",
        "purpose": "schedule_resolution_research_publishing_compaction_safety_judge",
        "default_model": DEFAULT_FAST_MODEL,
    },
    "reasoning": {
        "tier": "reasoning",
        "purpose": "orchestration_blurb_writing_self_eval_critique",
        "default_model": DEFAULT_REASONING_MODEL,
    },
    "custom": {
        "tier": "custom",
        "purpose": "custom_configured_model",
        "default_model": "",
    },
}


def get_fast_model() -> str:
    """Return the currently configured fast-tier model name."""
    return os.getenv("FAST_MODEL", FAST_MODEL) or DEFAULT_FAST_MODEL


def get_reasoning_model() -> str:
    """Return the currently configured reasoning-tier model name."""
    return os.getenv("REASONING_MODEL", REASONING_MODEL) or DEFAULT_REASONING_MODEL


def build_gemini_model(model_name: str, *, retry_attempts: int = 3) -> Gemini:
    """Construct an ADK ``Gemini`` model wrapper with bounded HTTP retries."""
    if not model_name or not model_name.strip():
        raise ValueError("model_name must be a non-empty string.")
    if retry_attempts < 1:
        raise ValueError("retry_attempts must be >= 1.")
    return Gemini(
        model=model_name.strip(),
        retry_options=types.HttpRetryOptions(attempts=retry_attempts),
    )


def build_generation_config(
    *,
    thinking_level: AllowedThinkingLevel = "low",
    timeout_ms: int = 60_000,
    max_output_tokens: int | None = None,
    temperature: float | None = None,
) -> types.GenerateContentConfig:
    """Build a Gemini 4-compatible ``GenerateContentConfig``.

    Uses ``ThinkingConfig(thinking_level=...)`` and never sets ``thinking_budget``
    or ``"minimal"``, which are invalid for Gemini 4 models.
    """
    normalized = thinking_level.lower()
    if normalized not in _ALLOWED_THINKING_LEVELS:
        raise ValueError(
            f"Unsupported thinking_level={thinking_level!r}; "
            f"must be one of {sorted(_ALLOWED_THINKING_LEVELS)}."
        )
    if timeout_ms <= 0:
        raise ValueError("timeout_ms must be positive.")

    kwargs: dict[str, object] = {
        "thinking_config": types.ThinkingConfig(thinking_level=normalized),
        "http_options": types.HttpOptions(timeout=timeout_ms),
    }
    if max_output_tokens is not None:
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive.")
        kwargs["max_output_tokens"] = max_output_tokens
    if temperature is not None:
        kwargs["temperature"] = temperature
    return types.GenerateContentConfig(**kwargs)


def get_model_tier(model_name: str) -> ModelTier:
    """Classify a model identifier into its routing tier for telemetry."""
    normalized = (model_name or "").strip().lower()
    fast_candidates = {
        FAST_MODEL.lower(),
        get_fast_model().lower(),
        DEFAULT_FAST_MODEL,
    }
    reasoning_candidates = {
        REASONING_MODEL.lower(),
        get_reasoning_model().lower(),
        DEFAULT_REASONING_MODEL,
    }
    if (
        normalized in fast_candidates
        or "hydrogen" in normalized
        or "flash" in normalized
    ):
        return "fast"
    if (
        normalized in reasoning_candidates
        or "neon" in normalized
        or "pro" in normalized
    ):
        return "reasoning"
    return "custom"


def get_model_telemetry_metadata(model_name: str) -> dict[str, str]:
    """Return structured tier metadata for observability logs and spans."""
    tier = get_model_tier(model_name)
    meta = dict(MODEL_TIER_METADATA[tier])
    meta["model_name"] = model_name
    return meta
